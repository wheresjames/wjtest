# Java: Eclipse Temurin's JDK into $PREFIX, and Maven into $PREFIX\maven (each pinned, checked).
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'jdk.zip'
Unpack 'jdk.zip'
$env:URL = $env:MAVEN_URL; $env:SHA256 = $env:MAVEN_SHA256; $env:VERSION = $env:MAVEN_VERSION
Fetch 'maven.zip'
$jdk = $env:PREFIX
$env:PREFIX = "$jdk\maven"
Unpack 'maven.zip'
$env:PREFIX = $jdk
