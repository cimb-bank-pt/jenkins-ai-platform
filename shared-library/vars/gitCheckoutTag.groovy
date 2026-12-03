// Check out an application repository at one tag, into a folder (default: app).
//   gitCheckoutTag(appGitUrl: 'https://github.com/o/r.git', appFullVersion: '1.1.0-dev',
//                  credentialsId: 'github-token', dir: 'app')
// Returns [GIT_COMMIT: <the commit the tag points at, 40 hex>]. For an annotated tag this is
// the commit, not the tag object, so Control Tower compares the right id.
def call(Map args) {
    def tag = args.appFullVersion ?: error('gitCheckoutTag: appFullVersion is required')
    def url = args.appGitUrl ?: error('gitCheckoutTag: appGitUrl is required')
    def commit = ''
    dir(args.dir ?: 'app') {
        checkout([
            $class: 'GitSCM',
            branches: [[name: "refs/tags/${tag}"]],
            userRemoteConfigs: [[
                url: url,
                credentialsId: args.credentialsId,
                refspec: "+refs/tags/${tag}:refs/tags/${tag}"
            ]]
        ])
        commit = sh(script: 'git rev-parse HEAD^{commit}', returnStdout: true).trim()
    }
    echo "Checked out ${url} at tag ${tag} (commit ${commit})"
    return [GIT_COMMIT: commit]
}
