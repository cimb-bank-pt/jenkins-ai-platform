// The bank's reconcile steps for one app folder of the config repository, moved here from
// the bank's cloudRunDeployPipeline.groovy WITHOUT CHANGES (generated, do not edit by hand:
// docs/make_reconcilers.py). Only "Deploy Service" is not here: the Control Tower gated deploy
// (athena check-deploy / athena deploy) replaces it.
//
// Each method keeps the bank's names: appDir, appName, changedFiles (String[], as the bank's
// split() gives it), PROJECT_ID and REGION.
//
// NOT gated by Control Tower: Eventarc triggers, jobs, Pub/Sub, worker pools, CREMA, scheduler.

def reconcileAgentEngine(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Reconcile Vertex AI Reasoning Engine (agentengine.yaml) ---
    if ((changedFiles.contains("${appDir}/agentengine.yaml") || changedFiles.contains("${appDir}/service.yaml")) && fileExists("${appDir}/agentengine.yaml")) {
        echo "-> Reconciling Vertex AI Reasoning Engine from ${appDir}/agentengine.yaml..."
        sh """
            set +x
            if ! command -v yq &> /dev/null; then wget https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 -O /usr/bin/yq && chmod +x /usr/bin/yq; fi
            if ! command -v jq &> /dev/null; then apt-get update && apt-get install -y jq; fi

            set -e
            DISPLAY_NAME=\$(yq eval '.spec.displayName' "${appDir}/agentengine.yaml")
            DESCRIPTION=\$(yq eval '.spec.description // "Agent Platform Sessions store"' "${appDir}/agentengine.yaml")
            AE_REGION=\$(yq eval '.spec.region // "${REGION}"' "${appDir}/agentengine.yaml")
            ENV_VAR_NAME=\$(yq eval '.spec.envVarName // "AGENT_ENGINE_SESSION_ID"' "${appDir}/agentengine.yaml")

            TOKEN=\$(gcloud auth print-access-token)
            API_BASE="https://\${AE_REGION}-aiplatform.googleapis.com/v1beta1"

            # 1. Idempotent Lookup by displayName
            EXISTING_NAME=\$(curl -s -H "Authorization: Bearer \${TOKEN}" \
                "\${API_BASE}/projects/${PROJECT_ID}/locations/\${AE_REGION}/reasoningEngines" \
                | jq -r --arg dn "\${DISPLAY_NAME}" \
                  '[.reasoningEngines[]? | select(.displayName == \$dn)] | sort_by(.createTime) | last | .name // empty')

            if [ -n "\${EXISTING_NAME}" ]; then
                ENGINE_ID=\$(echo "\${EXISTING_NAME}" | awk -F'/' '{print \$NF}')
                echo "   [SKIP] ReasoningEngine '\${DISPLAY_NAME}' already exists in \${AE_REGION} (ID: \${ENGINE_ID})"
            else
                echo "   [CREATE] Creating ReasoningEngine '\${DISPLAY_NAME}' in \${AE_REGION}..."
                OP_NAME=\$(curl -s -X POST \
                    -H "Authorization: Bearer \${TOKEN}" \
                    -H "Content-Type: application/json" \
                    "\${API_BASE}/projects/${PROJECT_ID}/locations/\${AE_REGION}/reasoningEngines" \
                    -d "\$(jq -n --arg dn "\${DISPLAY_NAME}" --arg desc "\${DESCRIPTION}" '{displayName: \$dn, description: \$desc}')" \
                    | jq -r '.name')

                if [ -z "\${OP_NAME}" ] || [ "\${OP_NAME}" = "null" ]; then
                    echo "   ERROR: Failed to initiate ReasoningEngine creation for '\${DISPLAY_NAME}'."
                    exit 1
                fi

                while true; do
                    OP_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" "\${API_BASE}/\${OP_NAME}")
                    DONE=\$(echo "\${OP_JSON}" | jq -r '.done // false')
                    if [ "\${DONE}" = "true" ]; then
                        ENGINE_ID=\$(echo "\${OP_JSON}" | jq -r '.response.name' | awk -F'/' '{print \$NF}')
                        break
                    fi
                    echo "   Waiting for ReasoningEngine LRO to complete..."
                    sleep 3
                done
                echo "   [CREATED] ReasoningEngine '\${DISPLAY_NAME}' -> ID: \${ENGINE_ID}"
            fi

            # 2. Inject resolved ENGINE_ID into service.yaml if present
            if [ -f "${appDir}/service.yaml" ] && [ -n "\${ENGINE_ID}" ] && [ -n "\${ENV_VAR_NAME}" ]; then
                echo "   Injecting \${ENV_VAR_NAME}=\${ENGINE_ID} into ${appDir}/service.yaml..."
                yq eval -i "(.spec.template.spec.containers[0].env[] | select(.name == \\"\${ENV_VAR_NAME}\\") | .value) = \\"\${ENGINE_ID}\\"" "${appDir}/service.yaml"
            fi
        """
        echo "-> Vertex AI Reasoning Engine reconciled successfully."
    } else if (changedFiles.contains("${appDir}/agentengine.yaml") && !fileExists("${appDir}/agentengine.yaml")) {
        echo "-> agentengine.yaml was deleted. Skipping Reasoning Engine reconciliation (must be deleted manually if desired to prevent session loss)."
    } else {
        echo "-> agentengine.yaml not changed. Skipping Reasoning Engine reconciliation."
    }
}

def reconcileRagEngine(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Reconcile Vertex AI RAG Engine Corpora (ragengine.yaml) ---
    if ((changedFiles.contains("${appDir}/ragengine.yaml") || changedFiles.contains("${appDir}/service.yaml")) && fileExists("${appDir}/ragengine.yaml")) {
        echo "-> Reconciling Vertex AI RAG Engine Corpora from ${appDir}/ragengine.yaml..."
        sh """
            set +x
            if ! command -v yq &> /dev/null; then wget https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 -O /usr/bin/yq && chmod +x /usr/bin/yq; fi
            if ! command -v jq &> /dev/null; then apt-get update && apt-get install -y jq; fi

            set -e
            DEFAULT_RAG_LOCATION=\$(yq eval '.spec.location // .spec.region // "us-central1"' "${appDir}/ragengine.yaml")
            CORPUS_COUNT=\$(yq eval '.spec.corpora | length' "${appDir}/ragengine.yaml")

            if [ "\${CORPUS_COUNT}" -gt 0 ]; then
                TOKEN=\$(gcloud auth print-access-token)
                API_BASE="https://\${DEFAULT_RAG_LOCATION}-aiplatform.googleapis.com/v1beta1"

                # Ensure project ragEngineConfig is not stuck on unprovisioned Spanner mode
                RAG_CFG_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" \
                    "\${API_BASE}/projects/${PROJECT_ID}/locations/\${DEFAULT_RAG_LOCATION}/ragEngineConfig")
                if echo "\${RAG_CFG_JSON}" | jq -e '.ragManagedDbConfig.spanner' &>/dev/null; then
                    echo "   [CONFIG] Switching project RAG Engine config in \${DEFAULT_RAG_LOCATION} from Spanner to Serverless mode..."
                    CFG_OP=\$(curl -s -X PATCH \
                        -H "Authorization: Bearer \${TOKEN}" \
                        -H "Content-Type: application/json" \
                        "\${API_BASE}/projects/${PROJECT_ID}/locations/\${DEFAULT_RAG_LOCATION}/ragEngineConfig" \
                        -d '{"ragManagedDbConfig": {"serverless": {}}}' | jq -r '.name // empty')
                    if [ -n "\${CFG_OP}" ] && [ "\${CFG_OP}" != "null" ]; then
                        while true; do
                            CFG_DONE=\$(curl -s -H "Authorization: Bearer \${TOKEN}" "\${API_BASE}/\${CFG_OP}" | jq -r '.done // false')
                            [ "\${CFG_DONE}" = "true" ] && break
                            sleep 2
                        done
                    fi
                fi

                # Fetch existing corpora in target project/location once
                CORPORA_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" \
                    "\${API_BASE}/projects/${PROJECT_ID}/locations/\${DEFAULT_RAG_LOCATION}/ragCorpora?pageSize=100")

                for idx in \$(seq 0 \$((CORPUS_COUNT - 1))); do
                    EXISTING_CORPUS_NAME=""
                    CORPUS_ID=""
                    DISPLAY_NAME=\$(yq eval ".spec.corpora[\${idx}].displayName" "${appDir}/ragengine.yaml")
                    DESCRIPTION=\$(yq eval ".spec.corpora[\${idx}].description // \\"Vertex AI RAG Corpus for \${DISPLAY_NAME}\\"" "${appDir}/ragengine.yaml")
                    ENV_VAR_NAME=\$(yq eval ".spec.corpora[\${idx}].envVarName // \\"\\"" "${appDir}/ragengine.yaml")
                    VALUE_FORMAT=\$(yq eval ".spec.corpora[\${idx}].valueFormat // \\"full\\"" "${appDir}/ragengine.yaml")

                    # 1a. Idempotent Lookup by displayName in target project
                    EXISTING_CORPUS_NAME=\$(echo "\${CORPORA_JSON}" | jq -r --arg dn "\${DISPLAY_NAME}" \
                        '[.ragCorpora[]? | select(.displayName == \$dn)] | sort_by(.createTime) | last | .name // empty')

                    if [ -n "\${EXISTING_CORPUS_NAME}" ]; then
                        CORPUS_ID=\$(echo "\${EXISTING_CORPUS_NAME}" | awk -F'/' '{print \$NF}')
                        echo "   [SKIP] RAG Corpus '\${DISPLAY_NAME}' already exists in \${DEFAULT_RAG_LOCATION} (ID: \${CORPUS_ID})"
                    else
                        # 1b. Brownfield fallback: check if current envVarName in service.yaml points to a corpus ID that exists in target PROJECT_ID
                        if [ -f "${appDir}/service.yaml" ] && [ -n "\${ENV_VAR_NAME}" ]; then
                            CURRENT_VAL=\$(yq eval "(.spec.template.spec.containers[0].env[] | select(.name == \\"\${ENV_VAR_NAME}\\") | .value) // \\"\\"" "${appDir}/service.yaml")
                            CURRENT_ID=\$(echo "\${CURRENT_VAL}" | awk -F'/' '{print \$NF}')
                            if [ -n "\${CURRENT_ID}" ] && [ "\${CURRENT_ID}" != "null" ]; then
                                EXISTING_CORPUS_NAME=\$(echo "\${CORPORA_JSON}" | jq -r --arg cid "/ragCorpora/\${CURRENT_ID}" \
                                    '[.ragCorpora[]? | select(.name | endswith(\$cid))] | first | .name // empty')
                                if [ -n "\${EXISTING_CORPUS_NAME}" ]; then
                                    ACTUAL_DN=\$(echo "\${CORPORA_JSON}" | jq -r --arg name "\${EXISTING_CORPUS_NAME}" \
                                        '.ragCorpora[]? | select(.name == \$name) | .displayName // empty')
                                    CORPUS_ID="\${CURRENT_ID}"
                                    echo "   [SKIP] RAG Corpus for \${ENV_VAR_NAME} already exists in ${PROJECT_ID} (ID: \${CORPUS_ID}, actual displayName: '\${ACTUAL_DN}')"
                                fi
                            fi
                        fi
                    fi

                    # 1c. Create Corpus if not found
                    if [ -z "\${EXISTING_CORPUS_NAME}" ]; then
                        echo "   [CREATE] Creating RAG Corpus '\${DISPLAY_NAME}' in \${DEFAULT_RAG_LOCATION}..."
                        OP_JSON_INIT=\$(curl -s -X POST \
                            -H "Authorization: Bearer \${TOKEN}" \
                            -H "Content-Type: application/json" \
                            "\${API_BASE}/projects/${PROJECT_ID}/locations/\${DEFAULT_RAG_LOCATION}/ragCorpora" \
                            -d "\$(jq -n --arg dn "\${DISPLAY_NAME}" --arg desc "\${DESCRIPTION}" '{displayName: \$dn, description: \$desc}')")
                        OP_NAME=\$(echo "\${OP_JSON_INIT}" | jq -r '.name // empty')

                        if [ -z "\${OP_NAME}" ] || [ "\${OP_NAME}" = "null" ]; then
                            echo "   ERROR: Failed to initiate RAG Corpus creation for '\${DISPLAY_NAME}': \${OP_JSON_INIT}"
                            exit 1
                        fi

                        while true; do
                            OP_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" "\${API_BASE}/\${OP_NAME}")
                            DONE=\$(echo "\${OP_JSON}" | jq -r '.done // false')
                            if [ "\${DONE}" = "true" ]; then
                                ERR_MSG=\$(echo "\${OP_JSON}" | jq -r '.error.message // empty')
                                if [ -n "\${ERR_MSG}" ]; then
                                    echo "   ERROR: RAG Corpus creation LRO failed for '\${DISPLAY_NAME}': \${ERR_MSG}"
                                    exit 1
                                fi
                                EXISTING_CORPUS_NAME=\$(echo "\${OP_JSON}" | jq -r '.response.name')
                                CORPUS_ID=\$(echo "\${EXISTING_CORPUS_NAME}" | awk -F'/' '{print \$NF}')
                                break
                            fi
                            echo "   Waiting for RAG Corpus LRO to complete..."
                            sleep 3
                        done
                        echo "   [CREATED] RAG Corpus '\${DISPLAY_NAME}' -> ID: \${CORPUS_ID}"
                    fi

                    # 2. Optional Idempotent GCS Document Import (batched up to 25 URIs per request)
                    URI_COUNT=\$(yq eval ".spec.corpora[\${idx}].importFiles.gcsUris | length // 0" "${appDir}/ragengine.yaml")
                    if [ "\${URI_COUNT}" -gt 0 ] && [ -n "\${EXISTING_CORPUS_NAME}" ]; then
                        CHUNK_SIZE=\$(yq eval ".spec.corpora[\${idx}].importFiles.chunkSize // 1024" "${appDir}/ragengine.yaml")
                        CHUNK_OVERLAP=\$(yq eval ".spec.corpora[\${idx}].importFiles.chunkOverlap // 200" "${appDir}/ragengine.yaml")
                        FILES_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" "\${API_BASE}/\${EXISTING_CORPUS_NAME}/ragFiles?pageSize=100")
                        EXISTING_FILE_COUNT=\$(echo "\${FILES_JSON}" | jq -r '.ragFiles | length // 0')

                        if [ "\${EXISTING_FILE_COUNT}" -ge "\${URI_COUNT}" ]; then
                            echo "   [SKIP] Corpus \${CORPUS_ID} already contains \${EXISTING_FILE_COUNT} indexed file(s) (>= \${URI_COUNT} declared); skipping import."
                        else
                            MISSING_URIS=()
                            for uidx in \$(seq 0 \$((URI_COUNT - 1))); do
                                GCS_URI=\$(yq eval ".spec.corpora[\${idx}].importFiles.gcsUris[\${uidx}]" "${appDir}/ragengine.yaml")
                                FILE_BASENAME=\$(basename "\${GCS_URI}")
                                ALREADY_IMPORTED=\$(echo "\${FILES_JSON}" | jq -r --arg uri "\${GCS_URI}" --arg bn "\${FILE_BASENAME}" \
                                    '[.ragFiles[]? | select((.gcsSource.uris[]? == \$uri) or (.displayName == \$bn))] | first | .name // empty')
                                if [ -n "\${ALREADY_IMPORTED}" ]; then
                                    echo "   [SKIP] RAG file '\${FILE_BASENAME}' already indexed in corpus \${CORPUS_ID}"
                                else
                                    MISSING_URIS+=("\${GCS_URI}")
                                fi
                            done

                            VALID_URIS=()
                            if [ "\${#MISSING_URIS[@]}" -gt 0 ]; then
                                if gcloud storage ls "\${MISSING_URIS[@]}" &>/dev/null; then
                                    VALID_URIS=("\${MISSING_URIS[@]}")
                                else
                                    for u in "\${MISSING_URIS[@]}"; do
                                        if gcloud storage ls "\${u}" &>/dev/null; then
                                            VALID_URIS+=("\${u}")
                                        else
                                            echo "   [WARN] GCS object '\${u}' does not exist yet in bucket; skipping RAG file import."
                                        fi
                                    done
                                fi
                            fi

                            BATCH_SIZE=25
                            TOTAL_VALID=\${#VALID_URIS[@]}
                            for ((bstart=0; bstart<TOTAL_VALID; bstart+=BATCH_SIZE)); do
                                BATCH_URIS=("\${VALID_URIS[@]:bstart:BATCH_SIZE}")
                                URIS_JSON=\$(printf '%s\\n' "\${BATCH_URIS[@]}" | jq -R . | jq -s .)
                                echo "   [IMPORT] Importing batch of \${#BATCH_URIS[@]} file(s) into corpus \${CORPUS_ID} (chunkSize=\${CHUNK_SIZE}, chunkOverlap=\${CHUNK_OVERLAP})..."
                                IMPORT_PAYLOAD=\$(jq -n \
                                    --argjson uris "\${URIS_JSON}" \
                                    --argjson cs "\${CHUNK_SIZE}" \
                                    --argjson co "\${CHUNK_OVERLAP}" \
                                    '{importRagFilesConfig: {gcsSource: {uris: \$uris}, ragFileTransformationConfig: {ragFileChunkingConfig: {fixedLengthChunking: {chunkSize: \$cs, chunkOverlap: \$co}}}}}')
                                IMPORT_OP=\$(curl -s -X POST \
                                    -H "Authorization: Bearer \${TOKEN}" \
                                    -H "Content-Type: application/json" \
                                    "\${API_BASE}/\${EXISTING_CORPUS_NAME}/ragFiles:import" \
                                    -d "\${IMPORT_PAYLOAD}" | jq -r '.name // empty')
                                if [ -n "\${IMPORT_OP}" ] && [ "\${IMPORT_OP}" != "null" ]; then
                                    while true; do
                                        IMP_JSON=\$(curl -s -H "Authorization: Bearer \${TOKEN}" "\${API_BASE}/\${IMPORT_OP}")
                                        IMP_DONE=\$(echo "\${IMP_JSON}" | jq -r '.done // false')
                                        if [ "\${IMP_DONE}" = "true" ]; then
                                            echo "   [IMPORTED] Completed import batch (\${#BATCH_URIS[@]} file(s)) into corpus \${CORPUS_ID}"
                                            break
                                        fi
                                        sleep 3
                                    done
                                else
                                    echo "   [WARN] Failed to start import LRO for batch in corpus \${CORPUS_ID}"
                                fi
                            done
                        fi
                    fi

                    # 3. Inject resolved Corpus Resource Name or ID into service.yaml
                    if [ -f "${appDir}/service.yaml" ] && [ -n "\${CORPUS_ID}" ] && [ -n "\${ENV_VAR_NAME}" ]; then
                        if [ "\${VALUE_FORMAT}" = "id" ]; then
                            INJECT_VAL="\${CORPUS_ID}"
                        else
                            INJECT_VAL="projects/${PROJECT_ID}/locations/\${DEFAULT_RAG_LOCATION}/ragCorpora/\${CORPUS_ID}"
                        fi
                        echo "   Injecting \${ENV_VAR_NAME}=\${INJECT_VAL} into ${appDir}/service.yaml..."
                        yq eval -i "(.spec.template.spec.containers[0].env[] | select(.name == \\"\${ENV_VAR_NAME}\\") | .value) = \\"\${INJECT_VAL}\\"" "${appDir}/service.yaml"
                    fi
                done
            fi
        """
        echo "-> Vertex AI RAG Engine Corpora reconciled successfully."
    } else if (changedFiles.contains("${appDir}/ragengine.yaml") && !fileExists("${appDir}/ragengine.yaml")) {
        echo "-> ragengine.yaml was deleted. Skipping RAG Engine reconciliation (corpora must be deleted manually if desired)."
    } else {
        echo "-> ragengine.yaml not changed. Skipping RAG Engine reconciliation."
    }
}

def deployTrigger(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy Trigger ---
    // This section handles the deployment of Eventarc triggers.
    // It supports multiple triggers per service by reading a list of trigger definitions from the trigger.yaml file.
    if (changedFiles.contains("${appDir}/trigger.yaml") && fileExists("${appDir}/trigger.yaml")) {
        echo "-> trigger.yaml changed. Recreating Eventarc triggers..."

        def triggerConfigs = readYaml file: "${appDir}/trigger.yaml", readDocuments: true

        if (!(triggerConfigs instanceof List)) {
            triggerConfigs = [triggerConfigs]
        }

        for (triggerConfig in triggerConfigs) {
            def resolvedName = triggerConfig.name ?: triggerConfig.metadata?.name
            def resolvedDest = triggerConfig.destination?.cloudRun ?: triggerConfig.spec?.destination?.cloudRun
            def resolvedSa = triggerConfig.serviceAccount ?: triggerConfig.spec?.serviceAccountName
            def resolvedFilters = triggerConfig.eventFilters ?: triggerConfig.spec?.matchingCriteria

            echo "--- Processing trigger: ${resolvedName} ---"

            // Validate
            if (!resolvedName) { error ".name (short name) not found in a trigger" }
            if (!resolvedDest?.service) { error ".destination.cloudRun.service not found in a trigger" }
            if (!resolvedSa) { error ".serviceAccount not found in a trigger" }
            if (!resolvedFilters) { error ".eventFilters not found in a trigger" }
            echo "-> Validation successful."

            // Extract and Construct Parameters
            def triggerName = resolvedName
            def location = REGION
            def destinationService = resolvedDest.service
            def destinationRegion = resolvedDest.region ?: REGION
            def destinationPath = resolvedDest.path ?: "/"
            def serviceAccount = resolvedSa
            def eventFilters = resolvedFilters.collect { filter ->
                if (filter.type == 'path-pattern') {
                    return "--event-filters-path-pattern=${filter.attribute}=${filter.value}"
                } else {
                    return "--event-filters=${filter.attribute}=${filter.value}"
                }
            }.join(' ')
            def transportTopicShortName = triggerConfig.transport?.pubsub?.topic ?: triggerConfig.spec?.transport?.pubsub?.topic
            def eventDataContentType = triggerConfig.eventDataContentType ?: triggerConfig.spec?.eventDataContentType
            def transportTopic = ""

            // Check and create topic
            if (transportTopicShortName) {
                transportTopic = "projects/${PROJECT_ID}/topics/${transportTopicShortName}"
                def schemaName = triggerConfig.transport?.pubsub?.schema

                echo "-> Checking for transport topic: ${transportTopic}..."
                def topicExists = sh(script: "gcloud pubsub topics describe ${transportTopic}", returnStatus: true) == 0

                if (schemaName) {
                    def schemaPath = "${appDir}/${schemaName}.json"

                    if (!fileExists(schemaPath)) {
                        error "ERROR: trigger.yaml for '${appName}' specifies schema '${schemaName}', but no ${schemaName}.json was found."
                    }

                    echo "-> Found ${schemaName}.json. Processing schema..."
                    def schemaContent = readFile(schemaPath).trim()

                    // Check if schema exists
                    def gcloudSchemaDescribeCmd = "gcloud pubsub schemas describe ${schemaName} --project=${PROJECT_ID}"
                    def schemaExistsInGcloud = sh(script: gcloudSchemaDescribeCmd, returnStatus: true) == 0

                    if (!schemaExistsInGcloud) {
                        echo "   Schema '${schemaName}' not found in GCP. Creating it..."
                        def gcloudSchemaCreateCmd = "gcloud pubsub schemas create ${schemaName} --project=${PROJECT_ID} --type=AVRO --definition='${schemaContent}'"
                        sh gcloudSchemaCreateCmd
                        echo "   Schema created successfully."
                    } else {
                        echo "   Schema '${schemaName}' already exists in GCP."
                    }

                    // Create topic with schema if it doesn't exist
                    if (!topicExists) {
                        echo "   Topic not found. Creating it now with schema..."
                        def gcloudTopicCreateCmd = "gcloud pubsub topics create ${transportTopicShortName} --project=${PROJECT_ID} --schema=${schemaName} --message-encoding=JSON"
                        sh gcloudTopicCreateCmd
                        echo "   Topic created successfully with schema."
                    } else {
                        echo "   Topic already exists."
                    }
                } else {
                    // Create topic without schema if it doesn't exist
                    if (!topicExists) {
                        echo "   Topic not found. Creating it now without schema..."
                        sh "gcloud pubsub topics create ${transportTopicShortName} --project=${PROJECT_ID}"
                        echo "   Topic created successfully."
                    } else {
                        echo "   Topic already exists."
                    }
                }
            }

            // Build gcloud commands
            def commonFlags = "--location=${location} " +
                "--destination-run-service=${destinationService} " +
                "--destination-run-region=${destinationRegion} " +
                "--destination-run-path=${destinationPath} " +
                "--service-account=${serviceAccount}"

            if (eventDataContentType) {
                commonFlags += " --event-data-content-type=${eventDataContentType}"
            }

            // Check if it's a Pub/Sub trigger for the --transport-topic flag
            def isPubsubTrigger = resolvedFilters.any { it.attribute == 'type' && it.value == 'google.cloud.pubsub.topic.v1.messagePublished' }

            def gcloudCreateCmd = "gcloud eventarc triggers create ${triggerName} ${commonFlags} ${eventFilters}"
            if (transportTopic && isPubsubTrigger) {
                gcloudCreateCmd += " --transport-topic=${transportTopic}"
            } else if (transportTopic) {
                echo "INFO: A transport topic was specified in trigger.yaml but the trigger type is not 'google.cloud.pubsub.topic.v1.messagePublished'. The --transport-topic flag will be ignored."
            }

            def gcloudUpdateCmd = "gcloud eventarc triggers update ${triggerName} ${commonFlags}"

            // Execute
            echo "-> Checking if trigger '${triggerName}' exists..."
            def triggerExists = sh(script: "gcloud eventarc triggers describe ${triggerName} --location=${location}", returnStatus: true) == 0

            if (triggerExists) {
                echo "-> Trigger exists. Attempting in-place update to avoid data loss..."
                def updateStatus = sh(script: gcloudUpdateCmd, returnStatus: true)
                if (updateStatus == 0) {
                    echo "-> Trigger '${triggerName}' updated successfully."
                } else {
                    echo "-> In-place update failed (possibly due to immutable field changes like filters or topics). Falling back to recreate..."
                    sh "gcloud eventarc triggers delete ${triggerName} --location=${location} --quiet || true"
                    sh gcloudCreateCmd
                    echo "-> Trigger '${triggerName}' recreated successfully."
                }
            } else {
                echo "-> Trigger does not exist. Creating new trigger..."
                sh gcloudCreateCmd
                echo "-> Trigger '${triggerName}' created successfully."
            }
        }
    } else if (changedFiles.contains("${appDir}/trigger.yaml") && !fileExists("${appDir}/trigger.yaml")) {
        echo "-> trigger.yaml was deleted. Skipping trigger deployment."
    } else {
        echo "-> trigger.yaml not changed. Skipping trigger deployment."
    }
}

def deployJob(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy Job ---
    if (changedFiles.contains("${appDir}/job.yaml") && fileExists("${appDir}/job.yaml")) {
        echo "-> job.yaml changed. Deploying Cloud Run Job..."
        sh "gcloud beta run jobs replace \"${appDir}/job.yaml\" --region=${REGION}"
        echo "-> Job '${appName}' deployed successfully."
    } else if (changedFiles.contains("${appDir}/job.yaml") && !fileExists("${appDir}/job.yaml")) {
        echo "-> job.yaml was deleted. Skipping job deployment."
    } else {
        echo "-> job.yaml not changed. Skipping job deployment."
    }
}

def deployListener(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy Pub/Sub (listener.yaml) ---
    if (changedFiles.contains("${appDir}/listener.yaml") && fileExists("${appDir}/listener.yaml")) {
        echo "-> listener.yaml changed. Deploying Pub/Sub topic and subscription..."
        sh """
            if ! command -v yq &> /dev/null; then wget https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 -O /usr/bin/yq && chmod +x /usr/bin/yq; fi
            if ! command -v jq &> /dev/null; then apt-get update && apt-get install -y jq; fi

            set -ex
            # Parse and deploy Topic(s)
            for TOPIC_NAME in \$(yq eval -N 'select(.kind == "PubSubTopic") | .metadata.name' "${appDir}/listener.yaml"); do
                if [ -n "\$TOPIC_NAME" ] && [ "\$TOPIC_NAME" != "null" ]; then
                    echo "Checking if Pub/Sub topic \$TOPIC_NAME exists..."
                    if ! gcloud pubsub topics describe "projects/${PROJECT_ID}/topics/\$TOPIC_NAME" &>/dev/null; then
                        echo "Topic does not exist. Creating..."
                        gcloud pubsub topics create "\$TOPIC_NAME" --project="${PROJECT_ID}"
                    else
                        echo "Topic already exists."
                    fi
                fi
            done

            # Parse and deploy Subscription(s)
            for SUB_NAME in \$(yq eval -N 'select(.kind == "PubSubSubscription") | .metadata.name' "${appDir}/listener.yaml"); do
                if [ -n "\$SUB_NAME" ] && [ "\$SUB_NAME" != "null" ]; then
                    echo "Checking if Pub/Sub subscription \$SUB_NAME exists..."
                    if ! gcloud pubsub subscriptions describe "projects/${PROJECT_ID}/subscriptions/\$SUB_NAME" &>/dev/null; then
                        echo "Subscription does not exist. Creating..."
                        TOPIC_REF=\$(yq eval -N "select(.kind == \\"PubSubSubscription\\" and .metadata.name == \\"\$SUB_NAME\\") | .spec.topicRef.name" "${appDir}/listener.yaml")
                        ACK_DEADLINE=\$(yq eval -N "select(.kind == \\"PubSubSubscription\\" and .metadata.name == \\"\$SUB_NAME\\") | .spec.ackDeadlineSeconds // 60" "${appDir}/listener.yaml")
                        DLQ_TOPIC=\$(yq eval -N "select(.kind == \\"PubSubSubscription\\" and .metadata.name == \\"\$SUB_NAME\\") | .spec.deadLetterPolicy.deadLetterTopicRef.name // \\"\\"" "${appDir}/listener.yaml")
                        MAX_DELIVERY=\$(yq eval -N "select(.kind == \\"PubSubSubscription\\" and .metadata.name == \\"\$SUB_NAME\\") | .spec.deadLetterPolicy.maxDeliveryAttempts // 5" "${appDir}/listener.yaml")
                        SUB_EXTRA_FLAGS=()
                        if [ -n "\$DLQ_TOPIC" ] && [ "\$DLQ_TOPIC" != "null" ]; then
                            SUB_EXTRA_FLAGS+=("--dead-letter-topic=projects/${PROJECT_ID}/topics/\$DLQ_TOPIC" "--max-delivery-attempts=\$MAX_DELIVERY")
                        fi
                        gcloud pubsub subscriptions create "\$SUB_NAME" \
                            --topic="projects/${PROJECT_ID}/topics/\$TOPIC_REF" \
                            --ack-deadline="\$ACK_DEADLINE" \
                            "\${SUB_EXTRA_FLAGS[@]}" \
                            --project="${PROJECT_ID}"
                    else
                        echo "Subscription already exists."
                    fi
                fi
            done
        """
        echo "-> Pub/Sub listener deployed successfully."
    } else if (changedFiles.contains("${appDir}/listener.yaml") && !fileExists("${appDir}/listener.yaml")) {
        echo "-> listener.yaml was deleted. Skipping listener deployment."
    } else {
        echo "-> listener.yaml not changed. Skipping listener deployment."
    }
}

def deployWorkerPool(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy Worker Pool ---
    if (changedFiles.contains("${appDir}/workerpool.yaml") && fileExists("${appDir}/workerpool.yaml")) {
        echo "-> workerpool.yaml changed. Deploying Cloud Run Worker Pool..."
        sh "gcloud beta run worker-pools replace \"${appDir}/workerpool.yaml\""
        echo "-> Worker Pool '${appName}' deployed successfully."
    } else if (changedFiles.contains("${appDir}/workerpool.yaml") && !fileExists("${appDir}/workerpool.yaml")) {
        echo "-> workerpool.yaml was deleted. Skipping worker pool deployment."
    } else {
        echo "-> workerpool.yaml not changed. Skipping worker pool deployment."
    }
}

def deployCrema(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy CREMA & Parameter Manager ---
    if (changedFiles.contains("${appDir}/crema.yaml") && fileExists("${appDir}/crema.yaml")) {
        echo "-> crema.yaml changed. Updating Parameter Manager and CREMA service..."
        sh """
            set +x
            if ! command -v yq &> /dev/null; then wget https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 -O /usr/bin/yq && chmod +x /usr/bin/yq; fi
            if ! command -v jq &> /dev/null; then apt-get update && apt-get install -y jq; fi

            set -ex
            PARAMETER_NAME="crema-config-${appName}"

            # Extract optional Cloud Run deployment overrides from crema.yaml before uploading to Parameter Manager
            CREMA_IMAGE=\$(yq eval '.image // .spec.image // ""' "${appDir}/crema.yaml")
            CREMA_CPU=\$(yq eval '.cpu // .resources.cpu // .spec.cpu // "1"' "${appDir}/crema.yaml")
            CREMA_MEMORY=\$(yq eval '.memory // .resources.memory // .spec.memory // "512Mi"' "${appDir}/crema.yaml")
            CREMA_CONCURRENCY=\$(yq eval '.concurrency // .maxConcurrency // .resources.concurrency // .spec.concurrency // .spec.maxConcurrency // ""' "${appDir}/crema.yaml")
            CREMA_MAX_INSTANCES=\$(yq eval '.maxInstances // .resources.maxInstances // .spec.maxInstances // ""' "${appDir}/crema.yaml")
            CREMA_NETWORK=\$(yq eval '.network // .spec.network // ""' "${appDir}/crema.yaml")
            CREMA_SUBNET=\$(yq eval '.subnet // .spec.subnet // ""' "${appDir}/crema.yaml")
            CREMA_VPC_EGRESS=\$(yq eval '.vpcEgress // .spec.vpcEgress // ""' "${appDir}/crema.yaml")
            CREMA_SECRETS=\$(yq eval '((.secrets // .spec.secrets // "") | (select(tag == "!!seq") | join(",")) // .)' "${appDir}/crema.yaml")

            if [ -z "\$CREMA_CPU" ] || [ "\$CREMA_CPU" = "null" ]; then CREMA_CPU="1"; fi
            if [ -z "\$CREMA_MEMORY" ] || [ "\$CREMA_MEMORY" = "null" ]; then CREMA_MEMORY="512Mi"; fi

            # Strip custom deployment fields so CremaConfig YAML schema validation in the CREMA container remains clean
            CLEAN_CREMA_YAML="/tmp/crema-clean-${appName}-${env.BUILD_NUMBER}.yaml"
            yq eval 'del(.image, .cpu, .memory, .concurrency, .maxConcurrency, .maxInstances, .resources, .network, .subnet, .vpcEgress, .secrets, .spec.image, .spec.cpu, .spec.memory, .spec.concurrency, .spec.maxConcurrency, .spec.maxInstances, .spec.resources, .spec.network, .spec.subnet, .spec.vpcEgress, .spec.secrets)' "${appDir}/crema.yaml" > "\$CLEAN_CREMA_YAML"

            # Create parameter if it does not exist
            if ! gcloud parametermanager parameters describe "\$PARAMETER_NAME" --location=global --project="${PROJECT_ID}" &>/dev/null; then
                echo "Creating parameter \$PARAMETER_NAME..."
                gcloud parametermanager parameters create "\$PARAMETER_NAME" \
                    --location=global \
                    --parameter-format=YAML \
                    --project="${PROJECT_ID}"
            fi

            # Upload a new version
            echo "Uploading crema config version..."
            VERSION_OUTPUT=\$(gcloud parametermanager parameters versions create "v-${env.BUILD_NUMBER}" \
                --location=global \
                --parameter="\$PARAMETER_NAME" \
                --payload-data-from-file="\$CLEAN_CREMA_YAML" \
                --project="${PROJECT_ID}" --format="json")
            rm -f "\$CLEAN_CREMA_YAML"

            # Extract version ID
            VERSION_NUMBER=\$(echo "\$VERSION_OUTPUT" | jq -r '.name' | awk -F'/' '{print \$NF}')
            echo "Created parameter version: \$VERSION_NUMBER"

            # Resolve the correct CREMA service account name
            # 1. Try to extract from workerpool.yaml or service.yaml if present
            CREMA_SA=""
            if [ -f "${appDir}/workerpool.yaml" ]; then
                CREMA_SA=\$(yq eval '.spec.template.spec.serviceAccountName // ""' "${appDir}/workerpool.yaml")
            fi
            if { [ -z "\$CREMA_SA" ] || [ "\$CREMA_SA" = "null" ]; } && [ -f "${appDir}/service.yaml" ]; then
                CREMA_SA=\$(yq eval '.spec.template.spec.serviceAccountName // ""' "${appDir}/service.yaml")
            fi
            if { [ -z "\$CREMA_SA" ] || [ "\$CREMA_SA" = "null" ]; } && [ -f "${appDir}/scheduler.yaml" ]; then
                CREMA_SA=\$(yq eval '.serviceAccount // ""' "${appDir}/scheduler.yaml")
            fi

            # 2. Fallback to default/dynamic SA if not found in manifests
            if [ -z "\$CREMA_SA" ] || [ "\$CREMA_SA" = "null" ]; then
                CREMA_SA="tcs-workload@${PROJECT_ID}.iam.gserviceaccount.com"
            fi

            # 3. Crema Architecture: Strategy C ("Scheduler Poke") only - eliminate idle costs
            MIN_INSTANCES=0
            CPU_THROTTLE_FLAG="--cpu-throttling"
            echo "Strategy C enforced: Configuring Crema with min-instances=0 and CPU throttling ON."

            # 4. Resolve Crema image dynamically (local project repo preferred, fallback to central)
            if [ -z "\$CREMA_IMAGE" ] || [ "\$CREMA_IMAGE" = "null" ]; then
                LOCAL_REPO=\$(gcloud artifacts repositories list --project="${PROJECT_ID}" --location="${REGION}" --filter="format:DOCKER" --format="value(name)" 2>/dev/null | head -n 1)
                if [ -n "\$LOCAL_REPO" ]; then
                    CREMA_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/\${LOCAL_REPO}/crema-autoscaler:1.0"
                else
                    CENTRAL_PROJECT="athena-aiplatfrom-non-prod"
                    if [[ "${PROJECT_ID}" == *"-prod" ]]; then
                        CENTRAL_PROJECT="athena-aiplatform-prod"
                    fi
                    CREMA_IMAGE="${REGION}-docker.pkg.dev/\${CENTRAL_PROJECT}/athena-aiplatform/crema-autoscaler:1.0"
                fi
            fi
            echo "Using CREMA image: \$CREMA_IMAGE"

            # 5. Build optional Cloud Run scaling/concurrency/VPC/secret flags
            EXTRA_DEPLOY_FLAGS=()
            if [ -n "\$CREMA_CONCURRENCY" ] && [ "\$CREMA_CONCURRENCY" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--concurrency=\${CREMA_CONCURRENCY}")
            fi
            if [ -n "\$CREMA_MAX_INSTANCES" ] && [ "\$CREMA_MAX_INSTANCES" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--max-instances=\${CREMA_MAX_INSTANCES}")
            fi
            if [ -n "\$CREMA_NETWORK" ] && [ "\$CREMA_NETWORK" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--network=\${CREMA_NETWORK}")
            fi
            if [ -n "\$CREMA_SUBNET" ] && [ "\$CREMA_SUBNET" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--subnet=\${CREMA_SUBNET}")
            fi
            if { [ -n "\$CREMA_NETWORK" ] && [ "\$CREMA_NETWORK" != "null" ]; } || { [ -n "\$CREMA_SUBNET" ] && [ "\$CREMA_SUBNET" != "null" ]; }; then
                if [ -z "\$CREMA_VPC_EGRESS" ] || [ "\$CREMA_VPC_EGRESS" = "null" ]; then
                    CREMA_VPC_EGRESS="all-traffic"
                fi
            fi
            if [ -n "\$CREMA_VPC_EGRESS" ] && [ "\$CREMA_VPC_EGRESS" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--vpc-egress=\${CREMA_VPC_EGRESS}")
            fi
            if [ -n "\$CREMA_SECRETS" ] && [ "\$CREMA_SECRETS" != "null" ]; then
                EXTRA_DEPLOY_FLAGS+=("--set-secrets=\${CREMA_SECRETS}")
            fi
            echo "Configuring CREMA resources: cpu=\${CREMA_CPU}, memory=\${CREMA_MEMORY} \${EXTRA_DEPLOY_FLAGS[*]}"

            # Deploy or update the CREMA Cloud Run Autoscaler service
            gcloud run deploy "${appName}-crema" \
                --image="\${CREMA_IMAGE}" \
                --region="${REGION}" \
                --service-account="\$CREMA_SA" \
                --min-instances="\${MIN_INSTANCES}" \
                --cpu="\${CREMA_CPU}" \
                --memory="\${CREMA_MEMORY}" \
                "\${EXTRA_DEPLOY_FLAGS[@]}" \
                --no-allow-unauthenticated \
                "\${CPU_THROTTLE_FLAG}" \
                --ingress=internal \
                --default-url \
                --base-image="us-central1-docker.pkg.dev/serverless-runtimes/google-24/runtimes/java25" \
                --labels=created-by=crema \
                --set-env-vars="CREMA_CONFIG=projects/${PROJECT_ID}/locations/global/parameters/\$PARAMETER_NAME/versions/\$VERSION_NUMBER,OUTPUT_SCALER_METRICS=True" \
                --project="${PROJECT_ID}"
        """
        echo "-> CREMA autoscaler and parameters deployed successfully."
    } else if (changedFiles.contains("${appDir}/crema.yaml") && !fileExists("${appDir}/crema.yaml")) {
        echo "-> crema.yaml was deleted. Skipping CREMA deployment."
    } else {
        echo "-> crema.yaml not changed. Skipping CREMA deployment."
    }
}

def deploySchedulerPoke(String appDir, String appName, String[] changedFiles, String PROJECT_ID, String REGION) {
    // --- Deploy Cloud Scheduler Poke (scheduler.yaml) ---
    if ((changedFiles.contains("${appDir}/scheduler.yaml") || changedFiles.contains("${appDir}/crema.yaml")) && fileExists("${appDir}/scheduler.yaml")) {
        echo "-> Deploying Cloud Scheduler Poke..."
        sh """
            if ! command -v yq &> /dev/null; then wget https://github.com/mikefarah/yq/releases/latest/download/yq_linux_amd64 -O /usr/bin/yq && chmod +x /usr/bin/yq; fi

            set -ex
            SCHEDULER_NAME=\$(yq eval '.name' "${appDir}/scheduler.yaml")
            SCHEDULER_CRON=\$(yq eval '.schedule' "${appDir}/scheduler.yaml")
            SCHEDULER_TZ=\$(yq eval '.timeZone // "Asia/Jakarta"' "${appDir}/scheduler.yaml")
            SCHEDULER_METHOD=\$(yq eval '.httpMethod // "POST"' "${appDir}/scheduler.yaml")
            SCHEDULER_PATH=\$(yq eval '.uriPath // "/scale"' "${appDir}/scheduler.yaml")
            SCHEDULER_SA=\$(yq eval '.serviceAccount' "${appDir}/scheduler.yaml")

            CREMA_SERVICE="${appName}-crema"
            echo "Fetching Crema service URL for \${CREMA_SERVICE}..."
            CREMA_URL=\$(gcloud run services describe "\${CREMA_SERVICE}" --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)' 2>/dev/null || true)

            if [ -n "\${CREMA_URL}" ] && [ "\${CREMA_URL}" != "null" ] && [ "\${CREMA_URL}" != "" ]; then
                TARGET_URL="\${CREMA_URL}\${SCHEDULER_PATH}"
                echo "Target endpoint resolved: \${TARGET_URL}"

                if gcloud scheduler jobs describe "\${SCHEDULER_NAME}" --location="${REGION}" --project="${PROJECT_ID}" &>/dev/null; then
                    echo "Cloud Scheduler job \${SCHEDULER_NAME} already exists. Updating..."
                    gcloud scheduler jobs update http "\${SCHEDULER_NAME}" \
                        --schedule="\${SCHEDULER_CRON}" \
                        --time-zone="\${SCHEDULER_TZ}" \
                        --uri="\${TARGET_URL}" \
                        --http-method="\${SCHEDULER_METHOD}" \
                        --oidc-service-account-email="\${SCHEDULER_SA}" \
                        --oidc-token-audience="\${CREMA_URL}" \
                        --location="${REGION}" \
                        --project="${PROJECT_ID}"
                else
                    echo "Cloud Scheduler job \${SCHEDULER_NAME} does not exist. Creating..."
                    gcloud scheduler jobs create http "\${SCHEDULER_NAME}" \
                        --schedule="\${SCHEDULER_CRON}" \
                        --time-zone="\${SCHEDULER_TZ}" \
                        --uri="\${TARGET_URL}" \
                        --http-method="\${SCHEDULER_METHOD}" \
                        --oidc-service-account-email="\${SCHEDULER_SA}" \
                        --oidc-token-audience="\${CREMA_URL}" \
                        --location="${REGION}" \
                        --project="${PROJECT_ID}"
                fi
            else
                echo "WARNING: Could not resolve URL for Crema service: \${CREMA_SERVICE}. Scheduler deployment skipped."
            fi
        """
        echo "-> Cloud Scheduler poke job deployed successfully."
    } else if (changedFiles.contains("${appDir}/scheduler.yaml") && !fileExists("${appDir}/scheduler.yaml")) {
        echo "-> scheduler.yaml was deleted. Skipping scheduler deployment."
    } else {
        echo "-> scheduler.yaml not changed. Skipping scheduler deployment."
    }
}

return this
