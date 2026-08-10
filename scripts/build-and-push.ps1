<#
.SYNOPSIS
    Builds the image for linux/amd64 (TrueNAS) and pushes it to GHCR.

.EXAMPLE
    # One-time login (classic PAT with write:packages scope):
    $env:CR_PAT = "ghp_..."
    $env:CR_PAT | docker login ghcr.io -u <github-user> --password-stdin

    .\scripts\build-and-push.ps1 -Owner <github-user> -Tag 1.0.0
#>
param(
    [Parameter(Mandatory = $true)][string]$Owner,
    [string]$Name = "pocket-tts-wyoming",
    [string]$Tag = "latest",
    [switch]$AlsoLatest
)

$ErrorActionPreference = "Stop"
$repo = "ghcr.io/$($Owner.ToLower())/$Name"
$root = Split-Path -Parent $PSScriptRoot

$tags = @("--tag", "${repo}:$Tag")
if ($AlsoLatest -and $Tag -ne "latest") { $tags += @("--tag", "${repo}:latest") }

Write-Host "Building ${repo}:$Tag for linux/amd64 ..." -ForegroundColor Cyan
docker buildx build `
    --platform linux/amd64 `
    @tags `
    --label "org.opencontainers.image.source=https://github.com/$Owner/$Name" `
    --push `
    $root

if ($LASTEXITCODE -ne 0) { throw "docker buildx build failed" }

Write-Host ""
Write-Host "Pushed ${repo}:$Tag" -ForegroundColor Green
Write-Host "Make the package public at https://github.com/users/$Owner/packages/container/$Name/settings"
Write-Host "(otherwise TrueNAS needs registry credentials to pull it)."
