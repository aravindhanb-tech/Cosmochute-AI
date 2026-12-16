# Checks and fixes

| Check | Fails when | Fix |
|---|---|---|
| model provider | Bedrock: no boto3, no AWS credentials or no BEDROCK_MODEL_ID; small model: no COSMO_MODEL_ENDPOINT | Set AWS credentials (or a role) and BEDROCK_MODEL_ID, or point COSMO_MODEL_ENDPOINT at an OpenAI-compatible server |
| tool schemas | a schema has fields the provider rejects | normalized automatically; a failure here is a bug to report |
| microsoft session | the request has no Microsoft sign-in | sign in again |
| usable tools | no source grants a READ tool | grant the Graph scopes / GitHub / GitLab access |
| live tool call | the source returned an error | read the detail (scope, token, network) |
| model round trip | the model errored, or answered without calling a tool | check model access in Bedrock / the endpoint's tool-calling support |
