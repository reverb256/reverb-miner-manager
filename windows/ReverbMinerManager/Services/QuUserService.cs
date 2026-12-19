using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    public class QuUserService : IDisposable
    {
        public async Task<List<SessionInfo>> GetSessionsAsync()
        {
            var sessions = new List<SessionInfo>();

            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "quser.exe",
                    Arguments = "",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    StandardOutputEncoding = System.Text.Encoding.UTF8
                };

                using var process = new Process { StartInfo = startInfo };
                process.Start();
                var output = await process.StandardOutput.ReadToEndAsync();
                await process.WaitForExitAsync();

                if (process.ExitCode == 0 && !string.IsNullOrWhiteSpace(output))
                {
                    var lines = output.Trim().Split('\n');
                    // Skip header line
                    for (int i = 1; i < lines.Length; i++)
                    {
                        var line = lines[i].Trim();
                        if (string.IsNullOrWhiteSpace(line)) continue;

                        var fields = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                        if (fields.Length >= 5)
                        {
                            sessions.Add(new SessionInfo
                            {
                                User = fields[0],
                                Session = fields[1],
                                Id = fields[2],
                                State = fields[3],
                                Idle = fields[4],
                                Logon = fields.Length > 5 ? string.Join(" ", fields[5..]) : ""
                            });
                        }
                    }
                }
            }
            catch
            {
                // Ignore errors
            }

            return sessions;
        }

        public void Dispose() { }
    }
}