// Log in to container registries before a build.
//   dockerLogin(dockerRegistries: [[name: 'asia-southeast2-docker.pkg.dev', provider: 'gcp']])
// provider 'gcp': a short-lived token of the agent's own Google account (the build agent runs
// as ct-build). No key file and no stored password. The bank's version also supports
// Artifactory with the buildUser credential; add that provider when it is needed.
def call(Map args) {
    for (registry in (args.dockerRegistries ?: [])) {
        if (registry.provider != 'gcp') {
            error("dockerLogin: provider '${registry.provider}' is not supported yet")
        }
        sh """
            set +x
            gcloud auth print-access-token | docker login -u oauth2accesstoken --password-stdin 'https://${registry.name}'
        """
    }
}
