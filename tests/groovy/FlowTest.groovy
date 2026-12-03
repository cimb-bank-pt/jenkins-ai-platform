// Runs pipelines/cloudrun/cloudRunDeployPipeline.groovy (and the real reconcilers.groovy) with
// fake Jenkins steps, and checks which steps run for each kind of merge.
// Usage: groovy FlowTest.groovy <jenkins-ai-platform folder>
def root = new File(args[0])

class BankSteps {
    List calls
    def reconcilers
    def methodMissing(String name, a) {
        calls << "bank ${name} ${a[0]}".toString()
        if (name == 'deployJob') reconcilers.deployJob(*a)
    }
}

def run(File root, Map s) {
    def calls = []
    def env = [WORKSPACE: '/ws', BUILD_URL: 'http://j/1', JOB_NAME: 'cloudrun-deploy-dev'] +
              (s.noCommit ? [:] : [commit: 'c0ffee']) + (s.env ?: [:])
    def b = new Binding()
    def currentBuild = [result: null]
    b.env = env
    b.currentBuild = currentBuild
    b.stage = { String n, Closure c -> calls << "stage ${n}"; c() }
    b.dir = { String d, Closure c -> c() }
    b.withEnv = { List l, Closure c -> l.each { def (k, v) = it.split('=', 2); env[k] = v }; c() }
    b.echo = { String m -> if (m.startsWith('-> WARNING') || m.contains('Nothing') || m.contains('Platform service')) calls << "echo ${m}" }
    b.error = { String m -> throw new RuntimeException(m) }
    b.checkout = { Map m -> calls << "checkout ${m.branches[0].name}" }
    b.githubCommitStatus = { Map m -> calls << "status ${m.state} ${m.context}" }
    b.cleanWs = { -> calls << 'cleanWs' }
    b.fileExists = { String p -> p.endsWith('gate.json') ? s.gate != null : (p in s.files) }
    b.readYaml = { Map m -> s.manifests[m.file] }
    b.readJSON = { Map m -> [decision: s.gate] }
    b.readFile = { Map m -> '' }
    b.sh = { arg ->
        String script = arg instanceof Map ? arg.script : arg
        if (script == 'git rev-parse HEAD') return 'c0ffee'
        if (script == 'git log -1 --format=%B') return s.message ?: 'Merge pull request #1'
        if (script.startsWith('git diff')) return s.changed.join('\n')
        if (script.contains(' athena ')) calls << ('athena ' + script.split(' athena ')[1].trim())
        else if (script.startsWith('gcloud') || script.contains('gcloud beta run jobs replace')) calls << script.trim()
        return ''
    }
    def shell = new GroovyShell(b)
    def reconcilers = shell.parse(new File(root, 'pipelines/cloudrun/reconcilers.groovy'))
    reconcilers.run()
    // Record the bank steps' calls; run the real deployJob so its moved code is exercised.
    def stub = new BankSteps(calls: calls, reconcilers: reconcilers)
    b.load = { String p -> stub }
    def pipeline = shell.parse(new File(root, 'pipelines/cloudrun/cloudRunDeployPipeline.groovy'))
    pipeline.run()
    def params = [environment: s.envName ?: 'dev', projectId: 'proj', region: 'asia-southeast2',
                  configRepoUrl: 'https://github.com/o/cloudrun-athena-dev.git', credentialsId: 'github-token',
                  commit_hash: '', parkingImage: s.parking ?: '',
                  controlTower: [apiUrl: 'https://ct', gateMode: 'enforce']]
    def failure = null
    try { pipeline.call(params) } catch (e) { failure = e.message }
    return [calls: calls*.toString(), failure: failure, env: env]
}

def pinned = [spec: [template: [spec: [containers: [[image: 'reg/a@sha256:' + 'b' * 64]]]]]]
def unbuilt = [spec: [template: [spec: [containers: [[image: 'reg/a:unbuilt']]]]]]
def failures = 0
def check = { String name, boolean ok, Map r -> println((ok ? 'ok    ' : 'FAIL  ') + name); if (!ok) { failures++; r.calls.each { println "        ${it}" }; println "        failure: ${r.failure}" } }

// 1. A normal image PR merge: one agent, one platform folder, one job-only app, a root file.
def r = run(root, [changed: ['aix-agent-greeter2/service.yaml', 'aix-infra-litellm/service.yaml', 'batch-app/job.yaml', 'README.md'],
                   files: ['aix-agent-greeter2/service.yaml', 'aix-infra-litellm/service.yaml', 'batch-app/job.yaml'],
                   manifests: ['aix-agent-greeter2/service.yaml': pinned], gate: 'allowed'])
def g = r.calls.findAll { it.startsWith('athena') || it.startsWith('bank') && it.endsWith('aix-agent-greeter2') }
check('agent: gate, then agentengine + ragengine, then deploy, then the other bank steps', g == [
    'athena check-deploy --env dev --app aix-agent-greeter2 --config-dir \'/ws/config\' --config-commit c0ffee',
    'bank reconcileAgentEngine aix-agent-greeter2', 'bank reconcileRagEngine aix-agent-greeter2',
    'athena deploy --env dev --app aix-agent-greeter2 --config-dir \'/ws/config\'',
    'bank deployTrigger aix-agent-greeter2', 'bank deployJob aix-agent-greeter2', 'bank deployListener aix-agent-greeter2',
    'bank deployWorkerPool aix-agent-greeter2', 'bank deployCrema aix-agent-greeter2', 'bank deploySchedulerPoke aix-agent-greeter2'], r)
check('platform folder aix-infra-litellm: nothing runs', !r.calls.any { it.contains('aix-infra-litellm') && !it.startsWith('echo') }, r)
check('job-only app: no gate, the bank job step runs (gcloud beta run jobs replace)',
      !r.calls.any { it.startsWith('athena') && it.contains('batch-app') } &&
      r.calls.contains('gcloud beta run jobs replace "batch-app/job.yaml" --region=asia-southeast2'), r)
check('root file README.md is not an app', !r.calls.any { it.contains('README') }, r)
check('Control Tower settings reach the CLI', r.env.CT_STATE_DIR == '/ws/.ct' && r.env.PIPELINE_NAME == 'cloudrun-deploy-dev' && r.env.PROJECT_ID == 'proj', r)
check('success status on the config commit, then cleanWs', r.calls[-2..-1] == ['status success jenkins/cloudrun-deploy-dev', 'cleanWs'] && r.failure == null, r)

// 2. [skip ci]
r = run(root, [changed: ['aix-agent-greeter2/service.yaml'], files: ['aix-agent-greeter2/service.yaml'],
               manifests: ['aix-agent-greeter2/service.yaml': pinned], gate: 'allowed', message: 'IaC manifest [skip ci]'])
check('[skip ci]: nothing deployed', !r.calls.any { it.startsWith('athena') || it.startsWith('bank') }, r)

// 3. Unbuilt image (IaC skeleton)
r = run(root, [changed: ['aix-agent-new/service.yaml'], files: ['aix-agent-new/service.yaml'],
               manifests: ['aix-agent-new/service.yaml': unbuilt], gate: 'allowed'])
check('unbuilt image: no gate, no deploy, no agentengine', !r.calls.any { it.startsWith('athena') || it.contains('reconcile') }, r)

// 4. Advisory mode, gate said no
r = run(root, [changed: ['aix-agent-greeter2/service.yaml'], files: ['aix-agent-greeter2/service.yaml'],
               manifests: ['aix-agent-greeter2/service.yaml': pinned], gate: 'blocked'])
check('advisory "no": gate asked, nothing deployed, no agentengine',
      r.calls.count { it.startsWith('athena check-deploy') } == 1 && !r.calls.any { it.startsWith('athena deploy') || it.contains('reconcile') }, r)

// 5. Webhook names another repository
r = run(root, [changed: [], files: [], manifests: [:], env: [webhookConfigRepoUrl: 'https://github.com/evil/repo.git']])
check('webhook for another repository: run fails before the checkout, failure status not sent (no commit)',
      r.failure?.contains('this job deploys only') && !r.calls.any { it.startsWith('checkout') } && r.calls[-1] == 'cleanWs', r)

// 6. Production with the parking image; webhook commit is checked out
r = run(root, [envName: 'prod', parking: 'reg/parking@sha256:' + 'c' * 64, changed: ['aix-agent-greeter2/service.yaml'],
               files: ['aix-agent-greeter2/service.yaml'], manifests: ['aix-agent-greeter2/service.yaml': pinned],
               gate: 'allowed', env: [commit: 'feedbeef']])
check('production: checkout of the webhook commit, deploy with the parking image',
      r.calls.contains('checkout feedbeef') &&
      r.calls.contains('athena deploy --env prod --app aix-agent-greeter2 --config-dir \'/ws/config\' --parking-image \'reg/parking@sha256:' + 'c' * 64 + '\''), r)

// 7. A manual run without commit_hash (the first run registers the trigger) deploys nothing
r = run(root, [changed: ['aix-agent-greeter2/service.yaml'], files: ['aix-agent-greeter2/service.yaml'],
               manifests: ['aix-agent-greeter2/service.yaml': pinned], gate: 'allowed', noCommit: true])
check('manual run without commit_hash: no checkout, nothing deployed, no status',
      !r.calls.any { it.startsWith('checkout') || it.startsWith('athena') || it.startsWith('bank') || it.startsWith('status') } &&
      r.failure == null && r.calls[-1] == 'cleanWs', r)

System.exit(failures)
