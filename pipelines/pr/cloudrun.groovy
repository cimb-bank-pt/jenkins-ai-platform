// Image PR on the environment's config repository (bank structure, GitHub API).
// Same steps as the bank's pr/cloudrun.groovy, with one change for Control Tower: the image is
// pinned by DIGEST (<registry>/<app>@sha256:...), not by tag. The deploy gate deploys only an
// image that the build reported, and a tag can be moved; a digest cannot.
//   cloudrunPrPipeline(credentialsId: 'github-token', appName: 'aix-agent-greeter2',
//       imageName: 'aix-agent-greeter2', imageDigest: 'sha256:...', appFullVersion: '1.1.0-dev',
//       configGitUrl: 'https://github.com/o/cloudrun-athena-dev.git', configRepoPath: 'aix-agent-greeter2',
//       configFile: 'service.yaml', dockerPushRegistry: [name: '...', repo: 'project/repo'])
def call(Map config = [:]) {
    if (!(config.imageDigest ==~ /sha256:[0-9a-f]{64}/)) {
        error("cloudrunPrPipeline: imageDigest must be sha256:<64 hex> (got '${config.imageDigest}')")
    }
    withCredentials([usernamePassword(credentialsId: config.credentialsId ?: 'github-token',
                                      usernameVariable: 'GITHUB_USER', passwordVariable: 'GITHUB_TOKEN')]) {
        withEnv([
            "IMAGE_REF=${config.dockerPushRegistry.name}/${config.dockerPushRegistry.repo}/${config.imageName ?: config.appName}@${config.imageDigest}",
            "APP_NAME=${config.appName}",
            "APP_FULL_VERSION=${config.appFullVersion}",
            "CONFIG_GIT_URL=${config.configGitUrl}",
            "YAML_PATH=${config.configRepoPath}/${config.configFile ?: 'service.yaml'}"
        ]) {
            sh '''
                set -eu
                # owner/name of the config repository, from https://github.com/<owner>/<name>.git
                CONFIG_REPO=$(echo "$CONFIG_GIT_URL" | sed -E 's#^https://github.com/##; s#\\.git$##')
                BRANCH="bot-bump-${APP_NAME}-to-${APP_FULL_VERSION}"
                echo "Image PR: ${YAML_PATH} in ${CONFIG_REPO} -> ${IMAGE_REF}"

                # 1. Clone the config repository (the token is masked in the log)
                rm -rf config-repo
                git clone --quiet --depth 1 "https://x-access-token:${GITHUB_TOKEN}@github.com/${CONFIG_REPO}.git" config-repo
                cd config-repo
                git config user.email "jenkins-ci@users.noreply.github.com"
                git config user.name "jenkins-ci"
                git checkout --quiet -b "$BRANCH"

                # 2. Pin the image digest in the manifest (Service, WorkerPool or Job)
                [ -f "$YAML_PATH" ] || { echo "Configuration file not found at $YAML_PATH"; exit 1; }
                case "$(yq eval '.kind' "$YAML_PATH")" in
                    Service|WorkerPool) yq eval -i '.spec.template.spec.containers[0].image = strenv(IMAGE_REF)' "$YAML_PATH" ;;
                    Job)                yq eval -i '.spec.template.spec.template.spec.containers[0].image = strenv(IMAGE_REF)' "$YAML_PATH" ;;
                    *) echo "Unknown YAML kind in $YAML_PATH"; exit 1 ;;
                esac

                if git diff --quiet; then
                    echo "The manifest already pins this image. No PR."
                    exit 0
                fi

                # 3. Commit and push the branch
                git add "$YAML_PATH"
                git commit --quiet -m "feat(${APP_NAME}): Bump image to ${APP_FULL_VERSION}"
                git push --quiet --force origin "$BRANCH"

                # 4. Open the PR to main, unless one is already open for this branch
                API="https://api.github.com/repos/${CONFIG_REPO}"
                AUTH="Authorization: Bearer ${GITHUB_TOKEN}"
                OWNER="${CONFIG_REPO%%/*}"
                OPEN=$(curl -sf -H "$AUTH" "${API}/pulls?state=open&head=${OWNER}:${BRANCH}" | jq 'length')
                if [ "$OPEN" -gt 0 ]; then
                    echo "A PR from ${BRANCH} is already open. No new PR."
                    exit 0
                fi
                jq -n --arg title "feat(${APP_NAME}): Bump image to ${APP_FULL_VERSION}" \
                      --arg head "$BRANCH" \
                      --arg body "Automated PR from Jenkins build ${BUILD_URL:-} . Pins ${IMAGE_REF} (the digest that the build reported to Control Tower)." \
                      '{title: $title, head: $head, base: "main", body: $body}' > ../pr.json
                curl -sf -X POST -H "$AUTH" -H 'Accept: application/vnd.github+json' "${API}/pulls" \
                     --data-binary @../pr.json | jq -r '"PR opened: " + .html_url'
            '''
        }
    }
}

return this
