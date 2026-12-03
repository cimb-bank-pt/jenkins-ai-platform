// Show the pipeline result on a commit in GitHub (the bank's bitbucketBuildStatusUpdater,
// for GitHub). States: pending, success, failure, error.
//   githubCommitStatus(appGitUrl: 'https://github.com/o/r.git', commit: '<40 hex>',
//                      state: 'pending', context: 'jenkins/cloudrun-service-dev',
//                      description: 'aix-agent-greeter2 1.1.0-dev')
// A failed status call only warns: it must never break the build.
def call(Map args) {
    def repo = githubRepo(args.appGitUrl)
    if (!repo) {
        echo "githubCommitStatus: not a GitHub URL (${args.appGitUrl}); skipping"
        return
    }
    def payload = groovy.json.JsonOutput.toJson([
        state: args.state,
        context: args.context ?: 'jenkins',
        description: (args.description ?: '').take(140),
        target_url: env.BUILD_URL ?: ''
    ])
    writeFile file: '.commit-status.json', text: payload
    withCredentials([usernamePassword(credentialsId: args.credentialsId ?: 'github-token',
                                      usernameVariable: 'GITHUB_USER', passwordVariable: 'GITHUB_TOKEN')]) {
        def code = sh(returnStdout: true, script: """
            set +x
            curl -s -o /dev/null -w '%{http_code}' -X POST \\
              -H "Authorization: Bearer \$GITHUB_TOKEN" -H 'Accept: application/vnd.github+json' \\
              'https://api.github.com/repos/${repo}/statuses/${args.commit}' \\
              --data-binary @.commit-status.json
        """).trim()
        if (code != '201') {
            echo "WARNING: GitHub commit status answered HTTP ${code}"
        }
    }
}

// owner/name from a GitHub URL, or null. @NonCPS: a regex Matcher must not live across a step.
@NonCPS
String githubRepo(String url) {
    def match = (url ?: '') =~ /github\.com[:\/]([^\/]+\/[^\/]+?)(\.git)?$/
    return match ? match[0][1] : null
}
