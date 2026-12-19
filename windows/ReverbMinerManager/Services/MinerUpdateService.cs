using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    public class MinerUpdateService : IDisposable
    {
        private readonly HttpClient _httpClient;
        private readonly NssmService _nssmService;
        private readonly MinerApiService _apiService;
        private readonly string _peakminerDir;
        private readonly string _stagingDir;

        public MinerUpdateService(NssmService nssmService, MinerApiService apiService)
        {
            _nssmService = nssmService;
            _apiService = apiService;
            var settings = AppSettings.Current;
            _peakminerDir = settings.MinerDirectory;
            _stagingDir = settings.StagingDirectory;
            _httpClient = new HttpClient
            {
                Timeout = TimeSpan.FromMinutes(5),
                DefaultRequestHeaders = { { "User-Agent", "ReverbMinerManager/1.0" } }
            };
            
            // Ensure staging directory exists
            Directory.CreateDirectory(_stagingDir);
        }

        // Check for latest releases
        public async Task<MinerReleaseInfo?> CheckForUpdatesAsync()
        {
            try
            {
                var peakminerRelease = await GetLatestPeakminerReleaseAsync();
                var xmrigRelease = await GetLatestXmrigReleaseAsync();
                
                var currentGpu = await _apiService.GetGpuMinerDataAsync();
                var currentCpu = await _apiService.GetCpuMinerDataAsync();
                
                var currentGpuVersion = ExtractVersion(currentGpu);
                var currentCpuVersion = ExtractVersion(currentCpu);
                
                return new MinerReleaseInfo
                {
                    Peakminer = new ReleaseDetail
                    {
                        LatestVersion = peakminerRelease?.TagName?.TrimStart('v') ?? "unknown",
                        CurrentVersion = currentGpuVersion ?? "unknown",
                        UpdateAvailable = peakminerRelease != null && currentGpuVersion != null && 
                            peakminerRelease.TagName.TrimStart('v') != currentGpuVersion,
                        // WINDOWS asset, not the Linux tarball. This app only runs
                        // on Windows, and the first matching ".tar.gz" is the
                        // Linux/HiveOS build: downloading it, extracting it and
                        // running --version gave "peakminer: not found", so the
                        // self-update could never stage a peakminer build. Prefer
                        // the explicit windows zip, and only fall back to a
                        // tarball if a release ever stops shipping one.
                        DownloadUrl = (peakminerRelease?.Assets?
                                          .Find(a => a.Name.EndsWith("-windows-x86_64.zip"))
                                      ?? peakminerRelease?.Assets?
                                          .Find(a => a.Name.EndsWith(".zip"))
                                      ?? peakminerRelease?.Assets?
                                          .Find(a => a.Name.EndsWith(".tar.gz")))?.BrowserDownloadUrl,
                        ReleaseNotes = peakminerRelease?.Body,
                        PublishedAt = peakminerRelease?.PublishedAt
                    },
                    Xmrig = new ReleaseDetail
                    {
                        LatestVersion = xmrigRelease?.TagName?.TrimStart('v') ?? "unknown",
                        CurrentVersion = currentCpuVersion ?? "unknown",
                        UpdateAvailable = xmrigRelease != null && currentCpuVersion != null && 
                            xmrigRelease.TagName.TrimStart('v') != currentCpuVersion,
                        DownloadUrl = xmrigRelease?.Assets?.Find(a => a.Name.Contains("win64") && a.Name.EndsWith(".zip"))?.BrowserDownloadUrl,
                        ReleaseNotes = xmrigRelease?.Body,
                        PublishedAt = xmrigRelease?.PublishedAt
                    }
                };
            }
            catch (Exception ex)
            {
                return new MinerReleaseInfo
                {
                    Error = ex.Message
                };
            }
        }

        private string? ExtractVersion(MinerApiResult result)
        {
            if (!result.Ok || result.Data == null) return null;
            
            // Try to get version from raw JSON or normalized data
            try
            {
                using var doc = JsonDocument.Parse(result.Raw);
                var root = doc.RootElement;
                
                // SRB format
                if (root.TryGetProperty("miner_version", out var ver))
                    return ver.GetString();
                
                // peakminer format
                if (root.TryGetProperty("version", out ver))
                    return ver.GetString();
                
                // xmrig format
                if (root.TryGetProperty("version", out ver))
                    return ver.GetString();
            }
            catch { }
            
            return null;
        }

        private async Task<GitHubRelease?> GetLatestPeakminerReleaseAsync()
        {
            var repo = AppSettings.Current.GpuUpdateRepo;
            if (string.IsNullOrWhiteSpace(repo)) return null;
            try
            {
                var url = $"https://api.github.com/repos/{repo.Trim('/')}/releases/latest";
                var response = await _httpClient.GetFromJsonAsync<GitHubRelease>(url);
                return response;
            }
            catch { return null; }
        }

        private async Task<GitHubRelease?> GetLatestXmrigReleaseAsync()
        {
            try
            {
                var response = await _httpClient.GetFromJsonAsync<GitHubRelease>(
                    "https://api.github.com/repos/xmrig/xmrig/releases/latest");
                return response;
            }
            catch { return null; }
        }

        // Download and stage update
        public async Task<UpdateResult> DownloadAndStageAsync(string minerType, string downloadUrl, string version)
        {
            try
            {
                var minerDir = Path.Combine(_stagingDir, $"{minerType}-{version}");
                Directory.CreateDirectory(minerDir);
                
                var archivePath = Path.Combine(minerDir, $"{minerType}-{version}.zip");
                
                // Download
                using var response = await _httpClient.GetAsync(downloadUrl, HttpCompletionOption.ResponseHeadersRead);
                response.EnsureSuccessStatusCode();
                
                using var fs = new FileStream(archivePath, FileMode.CreateNew);
                await response.Content.CopyToAsync(fs);
                
                // Extract
                var extractDir = Path.Combine(minerDir, "extracted");
                Directory.CreateDirectory(extractDir);
                
                if (archivePath.EndsWith(".tar.gz"))
                {
                    // Use system tar or extract manually
                    await ExtractTarGzAsync(archivePath, extractDir);
                }
                else if (archivePath.EndsWith(".zip"))
                {
                    ZipFile.ExtractToDirectory(archivePath, extractDir, true);
                }
                
                // Find the executable
                var exePath = FindExecutable(extractDir, minerType);
                if (exePath == null)
                {
                    return new UpdateResult { Success = false, Error = "Executable not found in archive" };
                }
                
                // Verify the staged binary runs. Informational only: a miner
                // that refuses to print a version is still a valid binary, and
                // an empty VersionOutput must not abort a working update.
                var versionOutput = await RunVersionCheckAsync(exePath);

                return new UpdateResult
                {
                    Success = true,
                    StagedPath = exePath,
                    VersionOutput = versionOutput,
                    Version = version
                };
            }
            catch (Exception ex)
            {
                return new UpdateResult { Success = false, Error = ex.Message };
            }
        }

        private async Task ExtractTarGzAsync(string archivePath, string extractDir)
        {
            // Use tar if available, otherwise fallback
            var startInfo = new ProcessStartInfo
            {
                FileName = "tar",
                Arguments = $"-xzf \"{archivePath}\" -C \"{extractDir}\"",
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                CreateNoWindow = true
            };
            
            using var process = Process.Start(startInfo);
            if (process != null)
            {
                await process.WaitForExitAsync();
            }
            else
            {
                // Fallback: use .NET's built-in support
                using var stream = File.OpenRead(archivePath);
                using var gzip = new System.IO.Compression.GZipStream(stream, CompressionMode.Decompress);
                // Note: Full tar extraction would need a library; this is a simplified fallback
                throw new NotSupportedException("tar.gz extraction requires tar command");
            }
        }

        private string? FindExecutable(string extractDir, string minerType)
        {
            var patterns = minerType switch
            {
                "peakminer" => new[] { "peakminer.exe", "peakminer" },
                "xmrig" => new[] { "xmrig.exe", "xmrig" },
                _ => new string[0]
            };
            
            foreach (var pattern in patterns)
            {
                var files = Directory.GetFiles(extractDir, pattern, SearchOption.AllDirectories);
                if (files.Length > 0)
                    return files[0];
            }
            return null;
        }

        private async Task<string> RunVersionCheckAsync(string exePath)
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = exePath,
                    Arguments = "--version",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    StandardOutputEncoding = System.Text.Encoding.UTF8
                };
                
                using var process = Process.Start(startInfo);
                if (process != null)
                {
                    var output = await process.StandardOutput.ReadToEndAsync();
                    await process.WaitForExitAsync();
                    return output.Trim();
                }
            }
            catch { }
            return "unknown";
        }

        // Perform the actual swap
        public async Task<UpdateResult> PerformSwapAsync(string minerType, string stagedExePath, string version)
        {
            try
            {
                var targetExePath = Path.Combine(_peakminerDir, minerType == "peakminer" ? "peakminer.exe" : "xmrig.exe");
                var backupPath = targetExePath + $".bak-{DateTime.Now:yyyyMMddHHmmss}";
                
                // Stop service
                var stopResult = minerType == "peakminer" 
                    ? await _nssmService.StopGpuMinerAsync()
                    : await _nssmService.StopCpuMinerAsync();
                
                if (!stopResult)
                {
                    return new UpdateResult { Success = false, Error = "Failed to stop miner service" };
                }
                
                // Wait for process to fully exit
                await Task.Delay(2000);
                
                // Backup current exe
                if (File.Exists(targetExePath))
                {
                    File.Copy(targetExePath, backupPath, true);
                }
                
                // Copy new exe
                File.Copy(stagedExePath, targetExePath, true);
                
                // Start service
                var startResult = minerType == "peakminer"
                    ? await _nssmService.StartGpuMinerAsync()
                    : await _nssmService.StartCpuMinerAsync();
                
                if (!startResult)
                {
                    // Rollback
                    if (File.Exists(backupPath))
                    {
                        File.Copy(backupPath, targetExePath, true);
                    }
                    await (minerType == "peakminer" 
                        ? _nssmService.StartGpuMinerAsync() 
                        : _nssmService.StartCpuMinerAsync());
                    
                    return new UpdateResult { Success = false, Error = "Failed to start miner after swap" };
                }
                
                // Wait and verify
                await Task.Delay(5000);
                
                var verifyResult = minerType == "peakminer"
                    ? await _apiService.GetGpuMinerDataAsync()
                    : await _apiService.GetCpuMinerDataAsync();
                
                var newVersion = ExtractVersion(verifyResult);
                if (newVersion == version)
                {
                    return new UpdateResult { Success = true, Version = newVersion };
                }
                else
                {
                    // Version mismatch - rollback
                    if (File.Exists(backupPath))
                    {
                        File.Copy(backupPath, targetExePath, true);
                    }
                    await (minerType == "peakminer" 
                        ? _nssmService.StartGpuMinerAsync() 
                        : _nssmService.StartCpuMinerAsync());
                    
                    return new UpdateResult { Success = false, Error = $"Version mismatch: expected {version}, got {newVersion}" };
                }
            }
            catch (Exception ex)
            {
                return new UpdateResult { Success = false, Error = ex.Message };
            }
        }

        // Full update flow
        public async Task<UpdateResult> UpdateMinerAsync(string minerType)
        {
            // 1. Check for updates
            var info = await CheckForUpdatesAsync();
            if (info == null || info.Error != null)
                return new UpdateResult { Success = false, Error = info?.Error ?? "Failed to check updates" };
            
            var detail = minerType == "peakminer" ? info.Peakminer : info.Xmrig;
            if (!detail.UpdateAvailable)
                return new UpdateResult { Success = false, Error = "Already on latest version" };
            
            if (string.IsNullOrEmpty(detail.DownloadUrl))
                return new UpdateResult { Success = false, Error = "No download URL available" };
            
            // 2. Download and stage
            var stageResult = await DownloadAndStageAsync(minerType, detail.DownloadUrl, detail.LatestVersion);
            if (!stageResult.Success)
                return stageResult;
            
            // 3. Perform swap
            return await PerformSwapAsync(minerType, stageResult.StagedPath!, detail.LatestVersion);
        }

        public void Dispose()
        {
            _httpClient?.Dispose();
        }
    }

    // Data models
    public class MinerReleaseInfo
    {
        public ReleaseDetail Peakminer { get; set; } = new();
        public ReleaseDetail Xmrig { get; set; } = new();
        public string? Error { get; set; }
    }

    public class ReleaseDetail
    {
        public string LatestVersion { get; set; } = string.Empty;
        public string CurrentVersion { get; set; } = string.Empty;
        public bool UpdateAvailable { get; set; }
        public string DownloadUrl { get; set; } = string.Empty;
        public string ReleaseNotes { get; set; } = string.Empty;
        public DateTime? PublishedAt { get; set; }
    }

    public class UpdateResult
    {
        public bool Success { get; set; }
        public string Error { get; set; } = string.Empty;
        public string StagedPath { get; set; } = string.Empty;
        public string Version { get; set; } = string.Empty;
        public string VersionOutput { get; set; } = string.Empty;
    }

    public class GitHubRelease
    {
        [JsonPropertyName("tag_name")]
        public string TagName { get; set; } = string.Empty;
        
        [JsonPropertyName("name")]
        public string Name { get; set; } = string.Empty;
        
        [JsonPropertyName("body")]
        public string Body { get; set; } = string.Empty;
        
        [JsonPropertyName("published_at")]
        public DateTime PublishedAt { get; set; }
        
        [JsonPropertyName("assets")]
        public List<GitHubAsset> Assets { get; set; } = new();
    }

    public class GitHubAsset
    {
        [JsonPropertyName("name")]
        public string Name { get; set; } = string.Empty;
        
        [JsonPropertyName("browser_download_url")]
        public string BrowserDownloadUrl { get; set; } = string.Empty;
        
        [JsonPropertyName("size")]
        public long Size { get; set; }
    }
}