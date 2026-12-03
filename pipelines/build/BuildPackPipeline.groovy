// Build steps for one tag of an app repository (bank structure + Control Tower).
//   Preparation          check out the app at the tag into ./app, mark the commit "pending"
//   Control Tower        athena check-commit: may this commit be built (dev) or promoted (prod)?
//                        A "no" stops here, before anything is built.
//   (prod stops here)    Control Tower answered with the image that passed testing.
//   Prepare IAST Seeker  optional, bank feature
//   Build Image          pack build --publish: <app>:<version>, <app>:latest, cache <app>:cache
//   Control Tower        athena report-build: digest + commit + eval cases
// Returns [commit: <40 hex>, digest: 'sha256:...'].
def call(String agentLabel, String pipelineEnvironment, body) {
    def pipelineParams = [:]
    body.resolveStrategy = Closure.DELEGATE_FIRST
    body.delegate = pipelineParams
    body()

    def controlTower = pipelineParams.controlTower
    def registry = pipelineParams.dockerPushRegistry
    def repoPath = "${registry.name}/${registry.repo}/${env.appName}"
    def versionedImage = "${repoPath}:${env.appFullVersion}"
    def image = [:]

    withEnv([
        "CT_API_URL=${controlTower.apiUrl}",
        "CT_GATE_MODE=${controlTower.gateMode ?: 'enforce'}",
        "CT_STATE_DIR=${env.WORKSPACE}/.ct",
        "PIPELINE_RUN_ID=${env.BUILD_URL}"
    ]) {
        stage('Preparation') {
            def scmVars = gitCheckoutTag(
                appGitUrl: env.appGitUrl,
                appFullVersion: env.appFullVersion,
                credentialsId: 'github-token',
                dir: 'app'
            )
            image.commit = scmVars.GIT_COMMIT
            env.APP_COMMIT = image.commit
            githubCommitStatus(
                appGitUrl: env.appGitUrl,
                commit: image.commit,
                state: 'pending',
                context: "jenkins/cloudrun-service-${pipelineEnvironment}",
                description: "${env.appName} ${env.appFullVersion}"
            )
        }

        stage('Control Tower: Commit Check') {
            athena("check-commit --env ${pipelineEnvironment} --app ${env.appName} " +
                   "--commit ${image.commit} --ref refs/tags/${env.appFullVersion}")
            def answer = readJSON file: '.ct/commit-check.json'
            if (answer.mode == 'reuse') {
                image.digest = answer.image_digest
            }
        }

        if (pipelineEnvironment == 'prod') {
            if (!image.digest) {
                error('Control Tower gave no tested image for this commit; nothing to promote.')
            }
            echo "Promote the tested image ${image.digest}. Nothing is built."
        } else {
            stage('Prepare IAST Seeker') {
                if (pipelineParams.get('installIASTSeeker', false)) {
                    def iastSeeker = load 'pipelines/utilities/installIASTSeeker.groovy'
                    dir('app') {
                        iastSeeker(repository: pipelineParams.IASTSeekerRepository)
                    }
                } else {
                    echo 'IAST Seeker installation is disabled. Skipping.'
                }
            }

            stage('Build Image') {
                dockerLogin(dockerRegistries: pipelineParams.dockerRegistries)
                // With IAST on, the build installs seeker-agent from a private index: pass a
                // short-lived token into the build only (pack --env is not kept in the image).
                def iastToken = pipelineParams.get('installIASTSeeker', false) ?
                    sh(script: 'gcloud auth print-access-token', returnStdout: true).trim() : ''
                def iastFlags = iastToken ?
                    '--env UV_INDEX_IAST_REPO_USERNAME --env UV_INDEX_IAST_REPO_PASSWORD' : ''
                withEnv(["UV_INDEX_IAST_REPO_USERNAME=oauth2accesstoken", "UV_INDEX_IAST_REPO_PASSWORD=${iastToken}"]) {
                    sh """
                        pack build '${versionedImage}' \\
                            --path app \\
                            --builder '${pipelineParams.builderImage}' \\
                            --publish \\
                            --pull-policy always \\
                            --cache-image '${repoPath}:cache' \\
                            --previous-image '${repoPath}:latest' \\
                            --tag '${repoPath}:latest' ${iastFlags}
                    """
                }
            }

            stage('Control Tower: Build Report') {
                athena("report-build --env ${pipelineEnvironment} --app ${env.appName} " +
                       "--commit ${image.commit} --tag ${env.appFullVersion} --image ${versionedImage} " +
                       "--cases app/evals/cases.yaml --cases-bucket ${controlTower.evalCasesBucket}")
                image.digest = readFile('.ct/digest').trim()
            }
        }
    }
    return image
}

// Runs the athena CLI from this repository (folder athena-pipeline) with uv.
void athena(String args) {
    sh "uv run --quiet --project '${env.WORKSPACE}/athena-pipeline' athena ${args}"
}

return this
