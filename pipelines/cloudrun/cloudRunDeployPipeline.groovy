// Deploy orchestrator for one config repository (bank structure + Control Tower gate).
// Trigger: a merge to main on cloudrun-athena-<env> (GitHub push webhook through the relay).
//
//   Checkout Configuration Repository   the merge commit into ./config
//   Analyze Changes and Deploy          for each app folder that the merge changed:
//     Control Tower gate      athena check-deploy: live IAM + pinned digest + identity.
//                             A "no" stops the run BEFORE anything changes in the cloud.
//     agentengine, ragengine  the bank's reconcile steps (unchanged), only after an allowed gate
//     Deploy Service          athena deploy: new revision (testing 100%, production 0% candidate),
//                             report, wait for the eval (+ sanity), production: traffic switch
//     trigger, job, listener, worker pool, CREMA, scheduler   the bank's steps (unchanged)
//
// Differences from the bank's file:
//   - "Deploy Service" (gcloud run services replace) is replaced by the gated deploy.
//   - The project comes from the job parameter, not from the webhook query string.
//   - The webhook may only name the configured config repository.
//   - A commit with [skip ci] deploys nothing (the IaC pipeline writes manifests with it).
//   - aix-infra-* folders (platform services) are not deployed here.
//   - A manual run deploys only the commit_hash it is given. Without one (for example the
//     first run, which registers the webhook trigger), it deploys nothing.
def call(Map params) {
    def reconcilers = load 'pipelines/cloudrun/reconcilers.groovy'
    def controlTower = params.controlTower
    def configDir = "${env.WORKSPACE}/config"
    def envName = params.environment
    def configRepoUrl
    def configCommit

    withEnv([
        "PROJECT_ID=${params.projectId}",
        "REGION=${params.region}",
        "CT_API_URL=${controlTower.apiUrl}",
        "CT_GATE_MODE=${controlTower.gateMode ?: 'enforce'}",
        "CT_STATE_DIR=${env.WORKSPACE}/.ct",
        "PIPELINE_RUN_ID=${env.BUILD_URL}",
        "PIPELINE_NAME=${env.JOB_NAME}"
    ]) {
        try {
            stage('Checkout Configuration Repository') {
                configRepoUrl = params.configRepoUrl
                if (present(env.webhookConfigRepoUrl) && env.webhookConfigRepoUrl != configRepoUrl) {
                    error("The webhook names ${env.webhookConfigRepoUrl}; this job deploys only ${configRepoUrl}.")
                }
                def checkoutCommit = present(params.commit_hash) ? params.commit_hash :
                                     present(env.commit) ? env.commit : null
                if (!checkoutCommit) {
                    echo "No webhook commit and no commit_hash: nothing to deploy. " +
                         "(A manual run needs commit_hash; this run only refreshed the job's trigger and parameters.)"
                    return
                }
                echo "Checking out commit: ${checkoutCommit} from ${configRepoUrl}"
                dir('config') {
                    checkout([
                        $class: 'GitSCM',
                        branches: [[name: checkoutCommit]],
                        userRemoteConfigs: [[url: configRepoUrl, credentialsId: params.credentialsId]]
                    ])
                    configCommit = sh(script: 'git rev-parse HEAD', returnStdout: true).trim()
                }
            }

            stage('Analyze Changes and Deploy') {
                if (!configCommit) {
                    return  // nothing checked out (see above)
                }
                dir('config') {
                    sh "gcloud config set project ${env.PROJECT_ID}"
                    def message = sh(script: 'git log -1 --format=%B', returnStdout: true)
                    // String[], as in the bank's file: the reconcile steps call contains() on it.
                    String[] changedFiles = sh(script: 'git diff --name-only HEAD^ HEAD', returnStdout: true).trim().split('\n')
                    def appDirs = changedFiles.findAll { it.contains('/') }.collect { it.split('/')[0] }.unique()

                    if (message.contains('[skip ci]')) {
                        echo "The commit message has [skip ci]. Nothing to deploy."
                    } else if (appDirs.isEmpty()) {
                        echo "No app folder changed in the merge commit. Nothing to do."
                    } else {
                        echo "--- Changed Files ---\n${changedFiles.join('\n')}\n---------------------"
                        for (String appDir in appDirs) {
                            deployApp(reconcilers, params, appDir, changedFiles, configDir, configCommit)
                        }
                        echo ""
                        echo "All changes processed."
                    }
                }
            }
        } catch (e) {
            currentBuild.result = 'FAILURE'
            throw e
        } finally {
            stage('Post-Deploy Actions') {
                if (configCommit) {
                    githubCommitStatus(
                        appGitUrl: configRepoUrl,
                        commit: configCommit,
                        state: currentBuild.result == 'FAILURE' ? 'failure' : 'success',
                        context: "jenkins/cloudrun-deploy-${envName}",
                        description: "deploy ${envName}"
                    )
                }
                cleanWs()
            }
        }
    }
}

// All steps for one app folder. Runs inside ./config (the bank's steps use relative paths).
void deployApp(reconcilers, Map params, String appDir, String[] changedFiles, String configDir,
               String configCommit) {
    def appName = appDir
    def envName = params.environment
    echo ""
    echo "====================================================="
    echo "Processing changes for application: ${appName}"
    echo "====================================================="

    if (appDir.startsWith('aix-infra-')) {
        echo "-> Platform service: not deployed by the agent pipeline (no Control Tower gate)."
        return
    }

    // The bank deploys the service when service.yaml, agentengine.yaml or ragengine.yaml changed.
    def serviceChanged = ['service.yaml', 'agentengine.yaml', 'ragengine.yaml'].any {
        changedFiles.contains("${appDir}/${it}".toString())
    }
    def serviceDeploy = serviceChanged && fileExists("${appDir}/service.yaml")
    if (serviceDeploy) {
        def image = readYaml(file: "${appDir}/service.yaml").spec?.template?.spec?.containers?.getAt(0)?.image ?: ''
        if (!image.contains('@sha256:')) {
            echo "-> ${appDir}/service.yaml has no built image yet (${image}). Nothing to deploy."
            serviceDeploy = false
        }
    }

    if (serviceDeploy) {
        echo "-> Control Tower gate for ${appName}..."
        athena("check-deploy --env ${envName} --app ${appName} --config-dir '${configDir}' " +
               "--config-commit ${configCommit}")
        // Enforce mode: a "no" already failed the step above. Advisory mode: it only warned.
        def gateFile = "${env.WORKSPACE}/.ct/${envName}/${appName}/gate.json"
        if (!fileExists(gateFile) || readJSON(file: gateFile).decision != 'allowed') {
            echo "-> WARNING: no allowed gate answer (advisory mode). The service is not deployed."
            serviceDeploy = false
        }
    }

    if (serviceDeploy) {
        reconcilers.reconcileAgentEngine(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
        reconcilers.reconcileRagEngine(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)

        // --- Deploy Service (Control Tower gated) ---
        echo "-> Deploying Cloud Run service ${appName} (Control Tower release)..."
        def parking = params.parkingImage ? " --parking-image '${params.parkingImage}'" : ''
        athena("deploy --env ${envName} --app ${appName} --config-dir '${configDir}'${parking}")
        echo "-> Service '${appName}' deployed successfully."
    } else {
        echo "-> No gated service deploy. Skipping agentengine, ragengine and service."
    }

    reconcilers.deployTrigger(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
    reconcilers.deployJob(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
    reconcilers.deployListener(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
    reconcilers.deployWorkerPool(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
    reconcilers.deployCrema(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
    reconcilers.deploySchedulerPoke(appDir, appName, changedFiles, env.PROJECT_ID, env.REGION)
}

boolean present(value) {
    return value != null && value != 'null' && value.toString().trim() != ''
}

// Runs the athena CLI from this repository (folder athena-pipeline) with uv.
void athena(String args) {
    sh "uv run --quiet --project '${env.WORKSPACE}/athena-pipeline' athena ${args}"
}

return this
