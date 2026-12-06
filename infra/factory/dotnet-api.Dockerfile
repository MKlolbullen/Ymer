# Sandbox image for the "dotnet-api" stack: the .NET 10 SDK (LTS), with the NuGet packages
# an ASP.NET Core API and its tests may use already restored into /opt/ymer/nuget, because
# builds run without network. Restores find them there and never reach nuget.org.
FROM mcr.microsoft.com/dotnet/sdk:10.0.404@sha256:cf3f65c82e25016f002204a1940137934f5a368b4fa7084b6b744b08a4832eff
ENV DOTNET_NOLOGO=1 \
    DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1 \
    DOTNET_GENERATE_ASPNET_CERTIFICATE=false \
    NUGET_PACKAGES=/opt/ymer/nuget
RUN mkdir -p /tmp/warm && cd /tmp/warm \
 && dotnet new web -n App -o src/App \
 && dotnet new xunit -n App.Tests -o tests/App.Tests \
 && dotnet add src/App package Microsoft.Data.Sqlite --version 10.0.15 \
 && dotnet remove tests/App.Tests package coverlet.collector \
 && dotnet add tests/App.Tests package Microsoft.NET.Test.Sdk --version 17.14.1 \
 && dotnet add tests/App.Tests package xunit --version 2.9.3 \
 && dotnet add tests/App.Tests package xunit.runner.visualstudio --version 3.1.4 \
 && dotnet add tests/App.Tests package Microsoft.AspNetCore.Mvc.Testing --version 10.0.15 \
 && dotnet add tests/App.Tests reference src/App/App.csproj \
 && dotnet test tests/App.Tests \
 && cd / && rm -rf /tmp/warm /root/.nuget/NuGet /root/.local/share/NuGet \
 && chmod -R a+rX /opt/ymer
# Builds run as nobody with a read-only root: no build servers, no audit lookups (no
# network), and the CLI's first-run files go to $HOME (/tmp).
ENV NuGetAudit=false \
    MSBUILDDISABLENODEREUSE=1 \
    DOTNET_CLI_USE_MSBUILD_SERVER=0 \
    UseSharedCompilation=false \
    DOTNET_CLI_HOME=/tmp \
    DOTNET_SKIP_WORKLOAD_INTEGRITY_CHECK=1
WORKDIR /work
