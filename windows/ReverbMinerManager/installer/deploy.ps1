<#
.SYNOPSIS
    Copy a published ReverbMinerManager build to a Windows host.

.DESCRIPTION
    Everything host-specific is a parameter. No host, user or path is baked in.

.EXAMPLE
    .\deploy.ps1 -TargetHost user@host -PublishDir .\publish
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$TargetHost,

    [string]$PublishDir = (Join-Path $PSScriptRoot '..\ReverbMinerManager\bin\Release\net10.0-windows\win-x64\publish'),

    [string]$RemoteDir = 'C:/Tools/ReverbMinerManager'
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path $PublishDir)) {
    throw "Publish directory not found: $PublishDir"
}

Write-Host "Deploying $PublishDir -> ${TargetHost}:$RemoteDir"
ssh $TargetHost "if not exist `"$RemoteDir`" mkdir `"$RemoteDir`""
scp -r "$PublishDir\*" "${TargetHost}:$RemoteDir/"
Write-Host "Done. Start it on the host with: `"$RemoteDir/ReverbMinerManager.exe`" /tray"
