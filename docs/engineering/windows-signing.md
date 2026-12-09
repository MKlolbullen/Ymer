# Windows release signing

This workflow signs and timestamps the Windows server installer, desktop setup
EXE, and desktop MSI with Microsoft Artifact Signing. PR runs and untagged
rehearsals still build unsigned test installers, without signing access.

Signing is optional. Until the seven variables below exist, a tagged release
publishes the installers unsigned and says so in the release notes (Windows
SmartScreen then warns on first launch). With all seven set, they are signed
and verified. A partial set fails the release. To forbid unsigned releases,
set the repository variable `YMER_REQUIRE_SIGNED_RELEASE` to `true`.
The job does not sign embedded executables or the installer-generated uninstaller.
Android keystore signing and Linux artifact attestations are separate.

## One-time setup

1. In Microsoft Artifact Signing, create or select a **Public Trust** certificate
   profile for the publisher. Use its account's regional endpoint.
2. Create a GitHub Actions environment named `windows-release-signing`.
   Restrict deployments to the protected release tags (`v*`); use required
   reviewers where available. Do not allow arbitrary branches into this environment.
3. For an Entra application/service principal, add a GitHub OIDC federated
   credential for that environment. For this repository, the subject is
   `repo:MKlolbullen/Ymer:environment:windows-release-signing`, the issuer is
   `https://token.actions.githubusercontent.com`, and the default Azure
   audience is `api://AzureADTokenExchange`. Scope the **Artifact Signing
   Certificate Profile Signer** role to the intended profile. Do not create a
   client secret or upload a PFX.
4. Add these **environment configuration variables** under the GitHub environment's
   Variables section, not in the repository source:

   | Variable | Value |
   | --- | --- |
   | `AZURE_CLIENT_ID` | Entra application's client ID |
   | `AZURE_TENANT_ID` | Entra tenant/directory ID |
   | `AZURE_SUBSCRIPTION_ID` | Azure subscription ID |
   | `YMER_WINDOWS_SIGNING_ENDPOINT` | Regional Artifact Signing HTTPS endpoint |
   | `YMER_WINDOWS_SIGNING_ACCOUNT` | Artifact Signing account name |
   | `YMER_WINDOWS_SIGNING_PROFILE` | Public Trust certificate profile name |
   | `YMER_WINDOWS_PUBLISHER_SUBJECT` | Exact certificate subject for that verified publisher, in Windows' `SignerCertificate.Subject` format |

Obtain the subject from a trusted sample signed with the intended profile:
`(Get-AuthenticodeSignature -LiteralPath 'sample.exe').SignerCertificate.Subject`.
Do not copy an identity from an unexpected or untrusted artifact.

## Release verification

On a tagged run the unsigned Windows files are staged separately and reach the
release evidence only through the signing job. That job requires successful
supply-chain checks. When signing is configured it timestamps the three
installers and verifies Windows trust, the expected publisher subject, and
timestamp presence; only then do the signed installers enter the evidence
archive, checksums, and attestations. When signing is not configured the same
job passes the three files on unchanged, after checking that they are exactly
the expected installers.

On a Windows machine with the Windows SDK, check each downloaded installer:

```powershell
signtool verify /pa /all /tw /v .\Ymer-Setup-VERSION.exe
(Get-AuthenticodeSignature -LiteralPath '.\Ymer-Setup-VERSION.exe').SignerCertificate.Subject
```

- [Microsoft Artifact Signing action and OIDC setup](https://github.com/Azure/artifact-signing-action#usage)
- [Microsoft SignTool verification reference](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
