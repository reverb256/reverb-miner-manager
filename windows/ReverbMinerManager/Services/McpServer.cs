using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Small embedded HTTP JSON-RPC (MCP-style) server for the Windows manager.
    /// Bind defaults to loopback. Read-only tools are always available when
    /// enabled; control requires McpAllowControl=true. Optional bearer auth uses
    /// the environment variable named by McpTokenEnv.
    /// </summary>
    public sealed class McpServer : IDisposable
    {
        private const string ProtocolVersion = "2024-11-05";
        private const string ServerName = "reverb-miner-manager-windows";
        private const string ServerVersion = "1.0.0";

        private readonly Func<object?> _statusProvider;
        private readonly Func<object?> _configProvider;
        private readonly Func<string, string, string?, Task<object>>? _controlHandler;
        private readonly Func<string, string, Task<object>>? _llmControlHandler;
        private TcpListener? _listener;
        private CancellationTokenSource? _cts;
        private Task? _loop;

        public McpServer(
            Func<object?> statusProvider,
            Func<object?> configProvider,
            Func<string, string, string?, Task<object>>? controlHandler = null,
            Func<string, string, Task<object>>? llmControlHandler = null)
        {
            _statusProvider = statusProvider;
            _configProvider = configProvider;
            _controlHandler = controlHandler;
            _llmControlHandler = llmControlHandler;
        }

        public void Start()
        {
            var settings = AppSettings.Current;
            if (!settings.McpEnabled) return;
            var host = string.IsNullOrWhiteSpace(settings.McpHost) ? "127.0.0.1" : settings.McpHost.Trim();
            IPAddress address;
            if (!IPAddress.TryParse(host, out var parsed))
            {
                address = host.Equals("localhost", StringComparison.OrdinalIgnoreCase)
                    ? IPAddress.Loopback
                    : IPAddress.Any;
            }
            else
            {
                address = parsed;
            }
            _listener = new TcpListener(address, settings.McpPort);
            _listener.Start();
            _cts = new CancellationTokenSource();
            var token = _cts.Token;
            var listener = _listener;
            _loop = Task.Run(() => AcceptLoopAsync(listener, token), token);
        }

        private async Task AcceptLoopAsync(TcpListener listener, CancellationToken token)
        {
            while (!token.IsCancellationRequested)
            {
                try
                {
                    var client = await listener.AcceptTcpClientAsync(token).ConfigureAwait(false);
                    _ = Task.Run(() => HandleClientAsync(client, token), token);
                }
                catch (OperationCanceledException) { break; }
                catch (ObjectDisposedException) { break; }
                catch (SocketException)
                {
                    if (token.IsCancellationRequested) break;
                    try { await Task.Delay(200, token).ConfigureAwait(false); }
                    catch (OperationCanceledException) { break; }
                }
                catch { break; }
            }
        }

        private sealed class HttpRequest
        {
            public string Method { get; set; } = string.Empty;
            public string Path { get; set; } = string.Empty;
            public Dictionary<string, string> Headers { get; } = new(StringComparer.OrdinalIgnoreCase);
            public string Body { get; set; } = string.Empty;
        }

        private static async Task<HttpRequest?> ReadRequestAsync(NetworkStream stream)
        {
            var buffer = new MemoryStream();
            var chunk = new byte[4096];
            int headerEnd = -1;
            while (headerEnd < 0)
            {
                var read = await stream.ReadAsync(chunk, 0, chunk.Length).ConfigureAwait(false);
                if (read <= 0) return null;
                buffer.Write(chunk, 0, read);
                if (buffer.Length > 65536) return null;
                var current = buffer.ToArray();
                headerEnd = IndexOfHeaderEnd(current);
            }

            var all = buffer.ToArray();
            var headerText = Encoding.ASCII.GetString(all, 0, headerEnd);
            var lines = headerText.Split("\r\n");
            var first = lines[0].Split(' ');
            if (first.Length < 2) return null;
            var request = new HttpRequest { Method = first[0].ToUpperInvariant(), Path = first[1] };
            for (var i = 1; i < lines.Length; i++)
            {
                var colon = lines[i].IndexOf(':');
                if (colon <= 0) continue;
                request.Headers[lines[i][..colon].Trim()] = lines[i][(colon + 1)..].Trim();
            }

            var contentLength = 0;
            if (request.Headers.TryGetValue("Content-Length", out var lengthText))
                int.TryParse(lengthText, out contentLength);
            if (contentLength < 0 || contentLength > 2 * 1024 * 1024) return null;

            var bodyStart = headerEnd + 4;
            var bodyBytes = new MemoryStream();
            var already = all.Length - bodyStart;
            if (already > 0) bodyBytes.Write(all, bodyStart, already);
            while (bodyBytes.Length < contentLength)
            {
                var remaining = contentLength - (int)bodyBytes.Length;
                var read = await stream.ReadAsync(chunk, 0, Math.Min(chunk.Length, remaining)).ConfigureAwait(false);
                if (read <= 0) break;
                bodyBytes.Write(chunk, 0, read);
            }
            request.Body = Encoding.UTF8.GetString(bodyBytes.ToArray(), 0, Math.Min(contentLength, (int)bodyBytes.Length));
            return request;
        }

        private static int IndexOfHeaderEnd(byte[] bytes)
        {
            for (var i = 0; i + 3 < bytes.Length; i++)
            {
                if (bytes[i] == 13 && bytes[i + 1] == 10 && bytes[i + 2] == 13 && bytes[i + 3] == 10)
                    return i;
            }
            return -1;
        }

        private async Task HandleClientAsync(TcpClient client, CancellationToken token)
        {
            try
            {
                using var _ = client;
                client.NoDelay = true;
                using var stream = client.GetStream();
                var request = await ReadRequestAsync(stream).ConfigureAwait(false);
                if (request == null) return;

                var path = request.Path.Split('?')[0];
                if (request.Method == "GET" && (path == "/health" || path == "/healthz"))
                {
                    var health = new JsonObject
                    {
                        ["ok"] = true,
                        ["server"] = ServerName,
                        ["version"] = ServerVersion,
                        ["protocolVersion"] = ProtocolVersion
                    };
                    await WriteResponseAsync(stream, 200, health.ToJsonString()).ConfigureAwait(false);
                    return;
                }

                if (request.Method != "POST" || !(path == "/" || path == "/mcp" || path == "/rpc"))
                {
                    await WriteResponseAsync(stream, 404, "{\"error\":\"not found\"}").ConfigureAwait(false);
                    return;
                }

                var settings = AppSettings.Current;
                var tokenEnv = string.IsNullOrWhiteSpace(settings.McpTokenEnv)
                    ? "REVERB_MINER_MCP_TOKEN" : settings.McpTokenEnv;
                var expectedToken = Environment.GetEnvironmentVariable(tokenEnv) ?? string.Empty;
                if (!string.IsNullOrEmpty(expectedToken))
                {
                    request.Headers.TryGetValue("Authorization", out var auth);
                    if (!string.Equals(auth, "Bearer " + expectedToken, StringComparison.Ordinal))
                    {
                        await WriteResponseAsync(stream, 401, ErrorResponse(null, -32001, "unauthorized").ToJsonString()).ConfigureAwait(false);
                        return;
                    }
                }

                JsonNode? parsed;
                try { parsed = JsonNode.Parse(request.Body); }
                catch
                {
                    await WriteResponseAsync(stream, 400, ErrorResponse(null, -32700, "Parse error").ToJsonString()).ConfigureAwait(false);
                    return;
                }

                if (parsed is JsonArray array)
                {
                    var responses = new JsonArray();
                    foreach (var item in array)
                    {
                        if (item is JsonObject obj)
                        {
                            var response = await HandleRpcAsync(obj, token).ConfigureAwait(false);
                            if (response != null) responses.Add(response);
                        }
                    }
                    if (responses.Count == 0)
                    {
                        await WriteResponseAsync(stream, 202, string.Empty).ConfigureAwait(false);
                    }
                    else
                    {
                        await WriteResponseAsync(stream, 200, responses.ToJsonString()).ConfigureAwait(false);
                    }
                    return;
                }

                if (parsed is not JsonObject message)
                {
                    await WriteResponseAsync(stream, 400, ErrorResponse(null, -32600, "Invalid Request").ToJsonString()).ConfigureAwait(false);
                    return;
                }

                var single = await HandleRpcAsync(message, token).ConfigureAwait(false);
                if (single == null)
                    await WriteResponseAsync(stream, 202, string.Empty).ConfigureAwait(false);
                else
                    await WriteResponseAsync(stream, 200, single.ToJsonString()).ConfigureAwait(false);
            }
            catch
            {
                // A broken client must never take the manager down.
            }
        }

        private static async Task WriteResponseAsync(NetworkStream stream, int status, string body)
        {
            var reason = status switch
            {
                200 => "OK",
                202 => "Accepted",
                400 => "Bad Request",
                401 => "Unauthorized",
                404 => "Not Found",
                _ => "OK"
            };
            var bodyBytes = Encoding.UTF8.GetBytes(body ?? string.Empty);
            var header = $"HTTP/1.1 {status} {reason}\r\n" +
                         "Content-Type: application/json\r\n" +
                         $"Content-Length: {bodyBytes.Length}\r\n" +
                         "Connection: close\r\n\r\n";
            var headerBytes = Encoding.ASCII.GetBytes(header);
            await stream.WriteAsync(headerBytes, 0, headerBytes.Length).ConfigureAwait(false);
            if (bodyBytes.Length > 0)
                await stream.WriteAsync(bodyBytes, 0, bodyBytes.Length).ConfigureAwait(false);
            await stream.FlushAsync().ConfigureAwait(false);
        }

        private static JsonObject ErrorResponse(JsonNode? id, int code, string message)
        {
            return new JsonObject
            {
                ["jsonrpc"] = "2.0",
                ["id"] = id == null ? null : JsonNode.Parse(id.ToJsonString()),
                ["error"] = new JsonObject { ["code"] = code, ["message"] = message }
            };
        }

        private static JsonNode? CloneId(JsonObject message)
        {
            return message.TryGetPropertyValue("id", out var id) && id != null
                ? JsonNode.Parse(id.ToJsonString()) : null;
        }

        private async Task<JsonObject?> HandleRpcAsync(JsonObject message, CancellationToken token)
        {
            var method = message["method"]?.GetValue<string>() ?? string.Empty;
            var hasId = message.ContainsKey("id");
            var id = CloneId(message);
            if (method == "notifications/initialized" || method == "notifications/cancelled")
                return null;
            if (!hasId && method.StartsWith("notifications/", StringComparison.Ordinal))
                return null;

            if (method == "initialize")
            {
                var result = new JsonObject
                {
                    ["protocolVersion"] = ProtocolVersion,
                    ["capabilities"] = new JsonObject { ["tools"] = new JsonObject { ["listChanged"] = false } },
                    ["serverInfo"] = new JsonObject { ["name"] = ServerName, ["version"] = ServerVersion },
                    ["instructions"] = "Reverb Miner Manager Windows tools. Control requires McpAllowControl=true."
                };
                return ResultResponse(id, result);
            }
            if (method == "ping") return ResultResponse(id, new JsonObject());
            if (method == "tools/list")
            {
                return ResultResponse(id, new JsonObject { ["tools"] = BuildTools() });
            }
            if (method == "tools/call")
            {
                var parameters = message["params"] as JsonObject;
                var name = parameters?["name"]?.GetValue<string>();
                if (string.IsNullOrWhiteSpace(name))
                    return ErrorResponse(id, -32602, "params.name is required");
                var arguments = parameters?["arguments"] as JsonObject ?? new JsonObject();
                try
                {
                    var payload = await CallToolAsync(name!, arguments, token).ConfigureAwait(false);
                    var text = payload.ToJsonString();
                    var result = new JsonObject
                    {
                        ["content"] = new JsonArray(new JsonObject { ["type"] = "text", ["text"] = text }),
                        ["structuredContent"] = JsonNode.Parse(text),
                        ["isError"] = false
                    };
                    return ResultResponse(id, result);
                }
                catch (Exception ex)
                {
                    var result = new JsonObject
                    {
                        ["content"] = new JsonArray(new JsonObject
                        {
                            ["type"] = "text",
                            ["text"] = $"{ex.GetType().Name}: {ex.Message}"
                        }),
                        ["isError"] = true
                    };
                    return ResultResponse(id, result);
                }
            }
            return ErrorResponse(id, -32601, $"Method not found: {method}");
        }

        private static JsonObject ResultResponse(JsonNode? id, JsonNode result)
        {
            return new JsonObject
            {
                ["jsonrpc"] = "2.0",
                ["id"] = id,
                ["result"] = result
            };
        }

        private static JsonArray BuildTools()
        {
            return new JsonArray
            {
                new JsonObject
                {
                    ["name"] = "manager_status",
                    ["description"] = "Return the Windows manager's latest miner, GPU, fleet, and alert snapshot.",
                    ["inputSchema"] = new JsonObject { ["type"] = "object", ["properties"] = new JsonObject() }
                },
                new JsonObject
                {
                    ["name"] = "manager_config",
                    ["description"] = "Return the active Windows manager configuration with tokens redacted.",
                    ["inputSchema"] = new JsonObject { ["type"] = "object", ["properties"] = new JsonObject() }
                },
                new JsonObject
                {
                    ["name"] = "manager_control",
                    ["description"] = "Control the local GPU or CPU miner service. Requires McpAllowControl=true.",
                    ["inputSchema"] = new JsonObject
                    {
                        ["type"] = "object",
                        ["properties"] = new JsonObject
                        {
                            ["miner"] = new JsonObject { ["type"] = "string", ["enum"] = new JsonArray("gpu", "cpu") },
                            ["action"] = new JsonObject
                            {
                                ["type"] = "string",
                                ["enum"] = new JsonArray("start", "stop", "pause", "resume", "restart", "set")
                            },
                            ["path"] = new JsonObject { ["type"] = "string", ["description"] = "Binary path used with action=set" }
                        },
                        ["required"] = new JsonArray("miner", "action")
                    }
                },
                new JsonObject
                {
                    ["name"] = "llm_status",
                    ["description"] = "Return the configured LLM serving lanes with health, served model/context, and control availability.",
                    ["inputSchema"] = new JsonObject { ["type"] = "object", ["properties"] = new JsonObject() }
                },
                new JsonObject
                {
                    ["name"] = "llm_control",
                    ["description"] = "Start, stop, or restart a local LLM lane. Requires McpAllowControl=true.",
                    ["inputSchema"] = new JsonObject
                    {
                        ["type"] = "object",
                        ["properties"] = new JsonObject
                        {
                            ["lane"] = new JsonObject { ["type"] = "string", ["description"] = "Configured LlmLanes Id" },
                            ["action"] = new JsonObject
                            {
                                ["type"] = "string",
                                ["enum"] = new JsonArray("start", "stop", "restart")
                            }
                        },
                        ["required"] = new JsonArray("lane", "action")
                    }
                }
            };
        }

        private async Task<JsonNode> CallToolAsync(string name, JsonObject arguments, CancellationToken token)
        {
            var settings = AppSettings.Current;
            if (name == "manager_config")
            {
                var node = JsonSerializer.SerializeToNode(_configProvider());
                Redact(node);
                return node ?? new JsonObject();
            }
            if (name == "manager_status")
            {
                var node = JsonSerializer.SerializeToNode(_statusProvider());
                return node ?? new JsonObject { ["status"] = "unavailable" };
            }
            if (name == "llm_status")
            {
                var node = JsonSerializer.SerializeToNode(_statusProvider());
                if (node is JsonObject obj && obj.TryGetPropertyValue("llm", out var llm) && llm != null)
                    return llm;
                return new JsonObject { ["lanes"] = new JsonArray() };
            }
            if (name == "llm_control")
            {
                if (!settings.McpAllowControl)
                    throw new InvalidOperationException("LLM control is disabled; set McpAllowControl=true in the config to enable it");
                if (_llmControlHandler == null)
                    throw new InvalidOperationException("no LLM control handler is configured");
                var lane = arguments["lane"]?.GetValue<string>() ?? string.Empty;
                var llmAction = arguments["action"]?.GetValue<string>() ?? string.Empty;
                if (string.IsNullOrWhiteSpace(lane) ||
                    !(llmAction == "start" || llmAction == "stop" || llmAction == "restart"))
                    throw new ArgumentException("lane is required and action must be start/stop/restart");
                var result = await _llmControlHandler(lane, llmAction).ConfigureAwait(false);
                return JsonSerializer.SerializeToNode(result) ?? new JsonObject { ["ok"] = false };
            }
            if (name == "manager_control")
            {
                if (!settings.McpAllowControl)
                    throw new InvalidOperationException("miner control is disabled; set McpAllowControl=true in the config to enable it");
                if (_controlHandler == null)
                    throw new InvalidOperationException("no control handler is configured");
                var miner = arguments["miner"]?.GetValue<string>() ?? string.Empty;
                var action = arguments["action"]?.GetValue<string>() ?? string.Empty;
                if ((miner != "gpu" && miner != "cpu") ||
                    !(action == "start" || action == "stop" || action == "pause" ||
                      action == "resume" || action == "restart" || action == "set"))
                    throw new ArgumentException("miner must be gpu/cpu and action must be start/stop/pause/resume/restart/set");
                var path = arguments["path"]?.GetValue<string>();
                var result = await _controlHandler(miner, action, path).ConfigureAwait(false);
                return JsonSerializer.SerializeToNode(result) ?? new JsonObject { ["ok"] = false };
            }
            throw new InvalidOperationException("unknown tool: " + name);
        }

        private static void Redact(JsonNode? node)
        {
            if (node is JsonObject obj)
            {
                var keys = new List<string>();
                foreach (var pair in obj) keys.Add(pair.Key);
                foreach (var key in keys)
                {
                    var lower = key.ToLowerInvariant();
                    if (lower.EndsWith("token") || lower.EndsWith("apikey") || lower.EndsWith("api_key") ||
                        lower.Contains("password") || lower == "secret")
                    {
                        obj[key] = "***";
                    }
                    else
                    {
                        Redact(obj[key]);
                    }
                }
            }
            else if (node is JsonArray array)
            {
                foreach (var item in array) Redact(item);
            }
        }

        public void Dispose()
        {
            try { _cts?.Cancel(); } catch { }
            try { _listener?.Stop(); } catch { }
            try { _loop?.Wait(500); } catch { }
            _cts?.Dispose();
            _cts = null;
            _listener = null;
            _loop = null;
        }
    }
}
