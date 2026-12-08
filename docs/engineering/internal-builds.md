# Private internal builds

This publishes an internal GitHub prerelease visible to people with access to
the private Ymer repository. It does not create an official `v*` release,
promote container images, or issue attestations. Never make the repository
public to distribute these builds.

## Set up the internal Android key once

On a trusted Windows PC with a JDK and authenticated GitHub CLI, run these
PowerShell commands from a private folder outside the repository. Choose and
back up a strong keystore password. Keep the keystore and password backed up
separately; do not send either in chat or commit them. Do not reuse the official
release or Play key.

```powershell
$repo = 'MKlolbullen/Ymer'
$keystore = Join-Path $PWD 'ymer-internal.p12'
if (Test-Path $keystore) { throw 'Keep the existing internal key. Do not replace it.' }

keytool -genkeypair -storetype PKCS12 -keystore $keystore -alias ymer-internal -keyalg RSA -keysize 3072 -validity 10000 -dname 'CN=Ymer Internal Testing'
if ($LASTEXITCODE -ne 0) { throw 'Keystore generation failed.' }
keytool -exportcert -keystore $keystore -alias ymer-internal -file ymer-internal-cert.der
if ($LASTEXITCODE -ne 0) { throw 'Certificate export failed.' }
$pin = (Get-FileHash ymer-internal-cert.der -Algorithm SHA256).Hash.ToLowerInvariant()

[Convert]::ToBase64String([IO.File]::ReadAllBytes($keystore)) | gh secret set YMER_INTERNAL_ANDROID_KEYSTORE_BASE64 --repo $repo
'ymer-internal' | gh secret set YMER_INTERNAL_ANDROID_KEY_ALIAS --repo $repo
gh secret set YMER_INTERNAL_ANDROID_KEY_PASSWORD --repo $repo
gh variable set YMER_INTERNAL_ANDROID_CERT_SHA256 --repo $repo --body $pin
```

Enter the same keystore password at the `gh secret set` prompt. The SHA-256
fingerprint pins the public certificate, not the password. Reuse this key:
updates signed by a different key are normally rejected. Back up app-local data
and uninstall the old throwaway-key build before the first internal installation.

## Publish and verify

From the repository's **Actions → Release → Run workflow**, select the default
branch, leave **tag** blank, and enable **internal**. Keep iOS unchecked. Or:

```powershell
gh workflow run release.yml --repo MKlolbullen/Ymer --ref main -f internal=true
```

The run publishes only after all required build jobs succeed and draft assets
are checked. The private prerelease includes the signed universal APK, unsigned
Windows server and desktop setup EXEs, Linux deb/AppImage, SHA256SUMS, and the
APK signing certificate fingerprint. Windows may show an unsigned-app warning.
Check the downloads against SHA256SUMS. On Android SDK Build Tools, verify the
APK with `apksigner verify --print-certs Ymer-Android-<version>.apk` and compare
its signer certificate SHA-256 with the pinned fingerprint. Rebuild future
versions with a larger Android version code using the normal version tool.
