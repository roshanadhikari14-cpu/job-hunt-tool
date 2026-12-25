# Builds a clean copy of this tool to give to someone else: code only, none of your personal data.
# Run:  powershell -ExecutionPolicy Bypass -File make_share_zip.ps1
# Leaves out: config.yaml (your passwords and answers), about_me.md, browser_profile (your logins),
# applications.db (your jobs, contacts and emails), logs, resume(s), .venv and generated files.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path $dir "job-tool-share"
$zip = Join-Path $dir "job-tool-share.zip"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
if (Test-Path $zip) { Remove-Item $zip -Force }
New-Item -ItemType Directory $out | Out-Null
New-Item -ItemType Directory (Join-Path $out "portals") | Out-Null
$files = Get-ChildItem $dir -File | Where-Object {
  $_.Extension -in ".py", ".bat", ".ps1", ".txt", ".md", ".html", ".yaml" -and
  $_.Name -notin "config.yaml", "about_me.md", "dashboard.html", "make_share_zip.ps1" }
$files | Copy-Item -Destination $out
Copy-Item (Join-Path $dir "make_share_zip.ps1") $out
Get-ChildItem (Join-Path $dir "portals") -Filter *.py | Copy-Item -Destination (Join-Path $out "portals")
Compress-Archive -Path "$out\*" -DestinationPath $zip
Remove-Item $out -Recurse -Force
Write-Host "Created $zip  - send this file to your friend."
