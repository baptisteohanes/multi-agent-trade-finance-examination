// one Container App (resource-table rows 8, 9; §3; interfaces §1, §5, §14).
// Called in a loop from resources.bicep (one call per azd service), wrapping avm/res/app/container-app:0.23.1.
// * Image: azd "exists or latest image" pattern. When the app already exists, the image of its main container
//   (containers[0]) is read from the live app and written back unchanged, so re-provisioning never reverts to the
//   placeholder and never swaps a digest for a tag. `azd deploy` itself sets a TAG (`:azd-deploy-<epoch>`); the S10
//   service hook `postdeploy` (Demo/scripts/hooks/Pin-ServiceImages.ps1) then moves the app to `<acr>/<repo>@sha256:...`
//   and locks the tag, so after a deploy the image kept here is the digest reference. Otherwise a public placeholder is used.
// * Port (DEV-036, an earlier run): ingress targetPort is `port` (8000) on EVERY provision, also the first one.
//   `azd deploy` changes only the image of the existing app (it keeps ingress, env and probes), so the port must be
//   right before the first deploy. The placeholder is the ASP.NET Core sample, which listens on the port given in
//   ASPNETCORE_HTTP_PORTS (set to `port` for the placeholder only), and the placeholder revision gets TCP probes on
//   `port`: they pass for the placeholder and, after `azd deploy` swaps the image, for the real service (uvicorn on
//   PORT = 8000) too. The next provision (exists = true) replaces them with the HTTP /healthz probes.
// * Identity: the app's pre-created user-assigned identity for ACR pull and every outbound call (interfaces §12.1).
// * Edge authentication: built-in auth with allowedApplications (mandatory, G0 D21) and allowedAudiences; null for the workbench.
targetScope = 'resourceGroup'

@description('Container App name ca-<service>-<env>.')
param name string

@description('azd service name (also the main container name).')
param serviceName string

param location string
param tags object
param environmentResourceId string
param identityResourceId string
param acrLoginServer string

@description('azd SERVICE_<NAME>_RESOURCE_EXISTS: keep the deployed image.')
param exists bool

@description('vCPU of the main container, as a string (for example 0.25).')
param cpu string

@description('Memory of the main container (for example 0.5Gi).')
param memory string

param minReplicas int
param maxReplicas int

@description('Port the service listens on (ingress targetPort and probes, from the first provision on; DEV-036).')
param port int

@description('Environment variables (name/value only; no secrets, interfaces §14).')
param env array

@description('Built-in authentication (authConfigs `current`), or null for no platform authentication (workbench).')
param authConfig object?

@description('Optional sidecar container (ClamAV for docs-service), or null.')
param sidecar object?

param enableTelemetry bool = false

// Placeholder (first provision only): ASP.NET Core sample on the .NET 10 LTS tag; Kestrel binds ASPNETCORE_HTTP_PORTS.
// Not k8se/quickstart: that image always listens on 80 (DEV-036). The ops-runner job keeps its own job placeholder.
var placeholderImage = 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0'

resource existingApp 'Microsoft.App/containerApps@2025-07-01' existing = if (exists) {
  name: name
}

var image = exists ? existingApp!.properties.template.containers[0].image : placeholderImage

// The same port in both states: the placeholder serves on it, so the first `azd deploy` never leaves ingress on 80.
var targetPort = port

var healthProbes = exists
  ? [
      {
        type: 'Liveness'
        httpGet: {
          path: '/healthz'
          port: port
        }
        initialDelaySeconds: 5
        periodSeconds: 30
        failureThreshold: 3
      }
      {
        type: 'Readiness'
        httpGet: {
          path: '/healthz'
          port: port
        }
        periodSeconds: 10
        failureThreshold: 3
      }
    ]
  : [
      // Placeholder revision and the first `azd deploy` revision (azd keeps the probes): TCP on `port` only, because the
      // placeholder has no /healthz. Startup allows 5 minutes for the image pull and the Python start.
      {
        type: 'Startup'
        tcpSocket: {
          port: port
        }
        initialDelaySeconds: 1
        periodSeconds: 10
        failureThreshold: 30
      }
      {
        type: 'Liveness'
        tcpSocket: {
          port: port
        }
        periodSeconds: 30
        failureThreshold: 3
      }
      {
        type: 'Readiness'
        tcpSocket: {
          port: port
        }
        periodSeconds: 10
        failureThreshold: 3
      }
    ]

// ASPNETCORE_HTTP_PORTS only while the placeholder runs (harmless to the Python services if `azd deploy` carries it
// over; the next provision with exists = true drops it).
var placeholderEnv = exists
  ? []
  : [
      {
        name: 'ASPNETCORE_HTTP_PORTS'
        value: string(port)
      }
    ]

var mainContainer = {
  name: serviceName
  image: image
  resources: {
    cpu: json(cpu)
    memory: memory
  }
  env: concat(
    env,
    [
      {
        name: 'PORT'
        value: string(port)
      }
    ],
    placeholderEnv
  )
  probes: healthProbes
}

var sidecarContainers = sidecar == null
  ? []
  : [
      {
        name: sidecar!.name
        image: sidecar!.image
        resources: {
          cpu: json(sidecar!.cpu)
          memory: sidecar!.memory
        }
        env: sidecar!.env
        probes: sidecar!.probes
      }
    ]

module app 'br/public:avm/res/app/container-app:0.23.1' = {
  name: 'app-${serviceName}-ca'
  params: {
    name: name
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: {
      userAssignedResourceIds: [
        identityResourceId
      ]
    }
    registries: [
      {
        server: acrLoginServer
        identity: identityResourceId
      }
    ]
    activeRevisionsMode: 'Single'
    ingressExternal: true
    ingressTargetPort: targetPort
    ingressTransport: 'auto'
    ingressAllowInsecure: false
    containers: concat([mainContainer], sidecarContainers)
    scaleSettings: {
      minReplicas: minReplicas
      maxReplicas: maxReplicas
      // Container Apps defaults, stated so the second what-if no longer lists them as removed (known-noise W06).
      cooldownPeriod: 300
      pollingInterval: 30
      rules: [
        {
          name: 'http-concurrency'
          http: {
            metadata: {
              concurrentRequests: '20'
            }
          }
        }
      ]
    }
    authConfig: authConfig
    enableTelemetry: enableTelemetry
  }
}

output name string = app.outputs.name
output resourceId string = app.outputs.resourceId
output fqdn string = app.outputs.fqdn
output uri string = 'https://${app.outputs.fqdn}'
