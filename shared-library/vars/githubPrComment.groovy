// Add a comment to a GitHub pull request (the IaC pipeline posts the terraform plan there).
//   githubPrComment(repoUrl: 'https://github.com/o/r.git', number: '12', body: 'text')
// A failed call only warns: it must never break the build.
def call(Map args) {
    def repo = githubRepo(args.repoUrl)
    if (!repo || !args.number) {
        echo "githubPrComment: no GitHub repository or PR number (${args.repoUrl} #${args.number}); skipping"
        return
    }
    writeFile file: '.pr-comment.json', text: groovy.json.JsonOutput.toJson([body: args.body ?: ''])
    withCredentials([usernamePassword(credentialsId: args.credentialsId ?: 'github-token',
                                      usernameVariable: 'GITHUB_USER', passwordVariable: 'GITHUB_TOKEN')]) {
        def code = sh(returnStdout: true, script: """
            set +x
            curl -s -o /dev/null -w '%{http_code}' -X POST \\
              -H "Authorization: Bearer \$GITHUB_TOKEN" -H 'Accept: application/vnd.github+json' \\
              'https://api.github.com/repos/${repo}/issues/${args.number}/comments' \\
              --data-binary @.pr-comment.json
        """).trim()
        if (code != '201') {
            echo "WARNING: GitHub PR comment answered HTTP ${code}"
        }
    }
}

// owner/name from a GitHub URL, or null. @NonCPS: a regex Matcher must not live across a step.
@NonCPS
String githubRepo(String url) {
    def match = (url ?: '') =~ /github\.com[:\/]([^\/]+\/[^\/]+?)(\.git)?$/
    return match ? match[0][1] : null
}
