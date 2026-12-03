#!/usr/bin/env bash
# Groovy checks without a Jenkins server:
#   Check.groovy     every Jenkinsfile and pipeline file compiles (Groovy 2.4, as in Jenkins)
#   FlowTest.groovy  the deploy orchestrator, run with fake Jenkins steps: which steps run for
#                    each kind of merge (agent, platform folder, job-only, [skip ci], ...)
# Needs Java 17 and the groovy-all 2.4.21 jar from Maven Central (GROOVY_JAR=<path>).
set -euo pipefail
cd "$(dirname "$0")/../.."
JAVA="${JAVA:-java}"
: "${GROOVY_JAR:?set GROOVY_JAR to groovy-all-2.4.21.jar}"
groovy() { "${JAVA}" -cp "${GROOVY_JAR}" groovy.ui.GroovyMain "$@" 2>&1 | grep -v '^WARNING'; }

# @NonCPS is a Jenkins annotation: remove it for the plain compiler.
tmp="$(mktemp -d)"; trap 'rm -rf "${tmp}"' EXIT
files=()
while IFS= read -r f; do
  sed 's/^@NonCPS$//' "${f}" > "${tmp}/$(echo "${f}" | tr '/' '_')"
  files+=("${tmp}/$(echo "${f}" | tr '/' '_')")
done < <(ls Jenkinsfile-* */Jenkinsfile-*; find pipelines shared-library -name '*.groovy')
groovy tests/groovy/Check.groovy "${files[@]}"
# Jenkins pipelines (CPS) reject syntax that plain Groovy accepts. Spread (*.) is one of them.
if grep -nE '\*\.[a-zA-Z]' Jenkinsfile-* */Jenkinsfile-* $(find pipelines shared-library -name '*.groovy') | grep -vE ':\s*//'; then
  echo "FAIL  spread operator (*.) is not supported in Jenkins pipelines"; exit 1
fi
echo "ok    no spread operator"
# Settings blocks run with DELEGATE_FIRST on a map: `params.` / `env.` inside them read map keys (null).
if awk '/servicePipeline .*\{$/,/^    \}$/' Jenkinsfile-* */Jenkinsfile-cloudrun-service-build | grep -nE '(params|env)\.'; then
  echo "FAIL  params./env. inside a settings block (read them into local variables first)"; exit 1
fi
echo "ok    no params/env inside settings blocks"
groovy tests/groovy/FlowTest.groovy .
