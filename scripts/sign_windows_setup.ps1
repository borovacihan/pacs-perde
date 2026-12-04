[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Setup,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{40}$')][string]$Thumbprint,
    [uri]$TimestampUrl = 'http://timestamp.digicert.com'
)

$ErrorActionPreference = 'Stop'
$setupPath = (Resolve-Path -LiteralPath $Setup).Path
$certificate = @(
    Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Thumbprint -eq $Thumbprint -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) }
)
if ($certificate.Count -ne 1) {
    throw 'The requested code-signing certificate with private-key access is not available in the current user certificate store.'
}

$signtool = (Get-Command signtool.exe -ErrorAction SilentlyContinue).Source
if (-not $signtool) {
    $sdkBin = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
    $signtool = Get-ChildItem -LiteralPath $sdkBin -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -as [version] } |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName 'x64\signtool.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
}
if (-not $signtool) { throw 'Windows SDK SignTool was not found.' }

& $signtool sign /sha1 $Thumbprint /fd SHA256 /tr $TimestampUrl.AbsoluteUri /td SHA256 $setupPath
if ($LASTEXITCODE -ne 0) { throw 'Signing or RFC 3161 timestamping failed.' }
& $signtool verify /pa /tw $setupPath
if ($LASTEXITCODE -ne 0) { throw 'Windows did not verify the timestamped Authenticode signature.' }

$signature = Get-AuthenticodeSignature -LiteralPath $setupPath
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $Thumbprint -or
    -not $signature.TimeStamperCertificate) {
    throw 'The setup signature, selected publisher certificate, or timestamp could not be verified.'
}
$signature | Select-Object Status, @{Name = 'Publisher'; Expression = { $_.SignerCertificate.Subject }}
