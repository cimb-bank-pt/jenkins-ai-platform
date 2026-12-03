// Service orchestrator: the image for one tag, then the image PR on the config repository.
// Same stages as the bank's servicePipeline.groovy. Control Tower is asked inside the build
// stage (BuildPackPipeline.groovy):
//   dev   commit check -> build -> build report -> PR pins the new digest
//   prod  commit check -> Control Tower names the tested digest -> PR pins that digest (no build)
return { String agentLabel, String pipelineEnvironment, Map params, body ->
    if (body == null && params instanceof Closure) {
        body = params
        params = [:]
    }
    params = params ?: [:]

    def pipelineParams = [:]
    body.resolveStrategy = Closure.DELEGATE_FIRST
    body.delegate = pipelineParams
    body()

    if (!env.appName?.trim() || !env.appFullVersion?.trim()) {
        // For example the first run of the job, which only registers the webhook trigger.
        echo 'No app and no tag: nothing to build.'
        return
    }

    def buildPackPipeline = load 'pipelines/build/BuildPackPipeline.groovy'
    def cloudrunPrPipeline = load 'pipelines/pr/cloudrun.groovy'

    def image  // [commit: <40 hex>, digest: 'sha256:...']

    try {
        stage(pipelineEnvironment == 'prod' ? 'Promote Tested Image' : 'Build Cloud Run Service Image') {
            image = buildPackPipeline(agentLabel, pipelineEnvironment, {
                builderImage = pipelineParams.builderImage
                dockerPushRegistry = pipelineParams.dockerPushRegistry
                dockerRegistries = pipelineParams.dockerRegistries
                installIASTSeeker = pipelineParams.get('installIASTSeeker', false)
                IASTSeekerRepository = pipelineParams.get('IASTSeekerRepository', '')
                controlTower = pipelineParams.controlTower
            })
        }

        stage('Generate Cloud Run Deployment PR') {
            // multiApp: one image goes into several app folders (bank feature). Control Tower
            // checks the image's own app (appName); the other folders follow that decision.
            // No spread operator (*.) here: Jenkins pipelines (CPS) do not support it.
            def multiApp = (params.multiApp as String) == 'true'
            def appFolders = multiApp ? params.appNames.split(',').collect { it.trim() } : [env.appName]
            for (String appFolder in appFolders) {
                cloudrunPrPipeline([
                    credentialsId: 'github-token',
                    appName: appFolder,
                    imageName: env.appName,
                    imageDigest: image.digest,
                    appFullVersion: env.appFullVersion,
                    configGitUrl: pipelineParams.configRepo.url,
                    configRepoPath: appFolder,
                    configFile: 'service.yaml',
                    dockerPushRegistry: pipelineParams.dockerPushRegistry
                ])
            }
        }
    } catch (e) {
        currentBuild.result = 'FAILURE'
        throw e
    } finally {
        stage('Post-Build Actions') {
            // APP_COMMIT is set right after the checkout, so a blocked commit check is
            // also shown on the commit in GitHub.
            if (env.APP_COMMIT) {
                githubCommitStatus(
                    appGitUrl: env.appGitUrl,
                    commit: env.APP_COMMIT,
                    state: currentBuild.result == 'FAILURE' ? 'failure' : 'success',
                    context: "jenkins/cloudrun-service-${pipelineEnvironment}",
                    description: "${env.appName} ${env.appFullVersion}"
                )
            }
            cleanWs()
        }
    }
}
