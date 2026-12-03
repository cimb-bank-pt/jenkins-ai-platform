// IAST Seeker (bank feature, optional): add the seeker-agent package from a private index to
// the app's pyproject.toml and refresh uv.lock. Run it inside the app folder.
// The pyproject edit lives in iast_pyproject.py (same folder), so it is plain, testable Python.
def call(Map config = [:]) {
    def repository = config.repository ?: error('installIASTSeeker: repository is required')
    if (!fileExists('pyproject.toml')) {
        error('pyproject.toml not found in the application repository root')
    }
    sh 'cp pyproject.toml pyproject.toml.backup'
    sh "uv run --quiet --no-project --with tomlkit python '${env.WORKSPACE}/pipelines/utilities/iast_pyproject.py' '${repository}'"
    sh '''
        export UV_INDEX_IAST_REPO_USERNAME=oauth2accesstoken
        export UV_INDEX_IAST_REPO_PASSWORD="$(gcloud auth print-access-token)"
        uv lock
    '''
    echo 'IAST Seeker added: pyproject.toml uses the iast-repo index and uv.lock is refreshed.'
}

return this
