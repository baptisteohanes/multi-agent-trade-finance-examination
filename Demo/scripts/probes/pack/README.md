# Probe pack files

These two files are copies of the LLD agent deployment pack files that the probe scripts read through `Get-PackFile` in `../lib/ProbeCommon.ps1`:

* `tools/openapi/mcp-tf-extraction.openapi.json`
* `apim/policies/mcp-tf-extraction.policy.xml`

The probes read them when they initialise the probe runtime (`../probes/Initialize-ProbeRuntime.ps1`). The full pack is not part of this repository.
