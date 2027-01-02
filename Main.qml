pragma ComponentBehavior: Bound

import QtQuick
import Quickshell
import Quickshell.Io
import "util/format.js" as Format
import "Model.js" as Model

// The data side of the miners panel. All polling and shelling out lives here,
// so Panel.qml only binds to finished records — the same split the first-party
// agents plugin uses between Main.qml and Panel.qml.
//
// poll.py owns the fleet definition, including each miner's EXACT systemd unit
// name. Unit names are data per host, never derived from a port: alpha runs
// Omarchy with hand-managed units, beta and gamma name theirs after their Nix
// instances. This QML never builds a systemctl command itself; miner-control
// resolves and validates every action.
Item {
  id: root
  visible: false

  property var settings: ({})
  property int refreshIntervalSec: Math.max(5, Number(setting("refreshIntervalSec", 10)))

  // Latest poll, normalized by poll.py.
  property var miners: []
  property var hosts: ({})
  property real totalHashrate: 0
  property real totalPower: 0
  property int gpuCount: 0
  property int onlineCount: 0
  property int configuredCount: 0
  property int pausedCount: 0

  // GPU fleet view (read-only; produced by gpu.py, cached ~20 s there).
  property var gpus: []
  property var gpuHosts: ({})
  // Live host power views: CPU package draw plus each host GPU's draw.
  property var hostPowers: []
  property var llmWorkloads: []
  property var imageAudioWorkloads: []
  property var transcodeWorkloads: []
  property var k8sNodes: []
  property var k8sPods: []
  property var modelFiles: []
  // AI rows — the k3s model servers the panel can control (poll.py's `ai`
  // section): managed / desired / paused, same contract as the miner rows.
  property var aiRows: []
  // Strata rows — one OpenAI-compatible inference endpoint per configured
  // host (poll.py's `strata` section), controlled over ssh by strata-control.
  property var strataRows: []
  property string strataError: ""
  property int gpuTotal: 0
  property int modelsLoaded: 0
  property int modelsOnDisk: 0
  // Live work, from totals.inference. Loaded models say what COULD run; these
  // say what IS running — busy llama.cpp slots plus ComfyUI queue runs. Two
  // idle loaded servers must read as no inference, not as two.
  property var inference: ({})
  readonly property int inferenceSlots: Number(inference.processingSlots || 0)
  readonly property int inferenceQueueRunning: Number(inference.queueRunning || 0)
  readonly property int inferenceQueuePending: Number(inference.queuePending || 0)
  readonly property int inferenceTokensIn: Number(inference.tokensIn || 0)
  readonly property int inferenceTokensOut: Number(inference.tokensOut || 0)
  readonly property bool inferenceBusy: Number(inference.active || 0) > 0
  property real vramUsed: 0
  property real vramTotal: 0

  readonly property int tempWarnC: Number(setting("tempWarnC", 70))
  readonly property int tempAlarmC: Number(setting("tempAlarmC", 80))
  // The bar's alert list: unreliable sensors are already excluded inside.
  readonly property var gpuAlertList: Model.gpuIssues(gpus, tempWarnC, tempAlarmC)

  property bool initialized: false
  property bool refreshing: false
  property string lastError: ""
  property real lastUpdatedAt: 0

  // Units with an action in flight, so a row can show progress and refuse a
  // second click without a second process. busyUnits is a plain object, which
  // QML cannot watch for internal change, so every mutation bumps this counter
  // and bindings depend on the counter instead.
  property var busyUnits: ({})
  property int busyRevision: 0

  // Human text for the action each busy key is running ("Stopping…"), so a
  // row can say WHAT is happening instead of a bare pending mark.
  property var pendingActions: ({})

  readonly property bool anyOnline: onlineCount > 0
  readonly property string pluginDir:
    Qt.resolvedUrl(".").toString().replace(/^file:\/\//, "").replace(/\/$/, "")

  signal actionFailed(string message)

  function setting(name, fallback) {
    var value = settings ? settings[name] : undefined
    return value === undefined || value === null ? fallback : value
  }

  function isBusy(unit) {
    return busyUnits[String(unit)] === true
  }

  function markBusy(unit, busy) {
    var next = ({})
    for (var key in busyUnits) next[key] = busyUnits[key]
    if (busy) next[String(unit)] = true
    else delete next[String(unit)]
    busyUnits = next
    busyRevision++
  }

  function setPending(keys, text) {
    var next = ({})
    for (var key in pendingActions) next[key] = pendingActions[key]
    for (var i = 0; i < keys.length; i++) next[String(keys[i])] = text
    pendingActions = next
    busyRevision++
  }

  function clearPending(keys) {
    var next = ({})
    for (var key in pendingActions) next[key] = pendingActions[key]
    for (var i = 0; i < keys.length; i++) delete next[String(keys[i])]
    pendingActions = next
    busyRevision++
  }

  function aiPending(id) {
    return String(pendingActions["ai:" + String(id)] || "")
  }

  // ------------------------------------------------------------------ poll

  function refresh() {
    if (pollProcess.running) return
    refreshing = true
    pollProcess.command = ["python3", pluginDir + "/poll.py"]
    pollProcess.running = true
    pollWatchdog.restart()
  }

  function applyPoll(text) {
    refreshing = false
    initialized = true

    var parsed
    try {
      parsed = JSON.parse(String(text || ""))
    } catch (error) {
      lastError = "The miner poller returned something unreadable"
      return
    }

    if (parsed && parsed.error) {
      lastError = String(parsed.error)
      console.warn("miners: poll failed:", lastError)
      return
    }

    lastError = ""
    // Formatting happens once here rather than in every delegate binding, and
    // it keeps MinerRow free of the number-scaling rules.
    var records = Array.isArray(parsed.miners) ? parsed.miners : []
    for (var i = 0; i < records.length; i++) {
      records[i].hashrateText = Format.formatHashrate(records[i].hashrate)
      records[i].powerText = Format.formatPower(records[i].power)
      records[i].xmrigText = Format.formatHashrate(records[i].xmrigHashrate || 0)
      records[i].xmrigRevenueText = root.xmrRevenueReady && Number(records[i].xmrigHashrate || 0) > 0
        ? Format.formatFiat(root.earningsDayXmrFiat(records[i].xmrigHashrate), root.xmrRevenueCurrency) + "/day"
        : ""
    }
    miners = records
    hosts = parsed.hosts || ({})
    var totals = parsed.totals || ({})
    totalHashrate = Number(totals.hashrate || 0)
    totalPower = Number(totals.power || 0)
    gpuCount = Number(totals.gpus || 0)
    onlineCount = Number(totals.online || 0)
    configuredCount = Number(totals.configured || 0)
    pausedCount = Number(totals.paused || 0)

    // ---- GPU fleet view ------------------------------------------------
    var gpuRecords = Array.isArray(parsed.gpus) ? parsed.gpus : []
    for (var g = 0; g < gpuRecords.length; g++) {
      var gpu = gpuRecords[g]
      gpu.shortName = Model.gpuShortName(gpu.name)
      gpu.utilText = (gpu.util === null || gpu.util === undefined) ? "—" : Math.round(gpu.util) + "%"
      gpu.vramText = (!gpu.vramTotal) ? "—"
        : Format.formatMiB(gpu.vramUsed || 0) + " / " + Format.formatMiB(gpu.vramTotal)
      gpu.vramRatio = gpu.vramTotal > 0 ? Math.min(1, (gpu.vramUsed || 0) / gpu.vramTotal) : -1
      gpu.powerText = Format.formatPower(gpu.power)
      gpu.tempText = Format.formatTemp(gpu.temp)
      gpu.fanText = Format.formatFan(gpu.fan)
      var clocks = []
      if (gpu.clockCore) clocks.push(String(Math.round(gpu.clockCore)))
      if (gpu.clockMem) clocks.push(String(Math.round(gpu.clockMem)))
      gpu.clockText = clocks.length > 0 ? clocks.join("/") + " MHz" : ""
    }
    gpus = gpuRecords
    gpuHosts = parsed.gpuHosts || ({})
    var powerViews = []
    var hostKeys = Object.keys(gpuHosts).sort()
    for (var h = 0; h < hostKeys.length; h++) {
      var hostName = hostKeys[h]
      var hostInfo = gpuHosts[hostName] || ({})
      if (hostInfo.cpuPower === undefined) continue
      var entries = [{ label: "CPU", value: Format.formatPower(hostInfo.cpuPower) }]
      var watts = Number(hostInfo.cpuPower || 0)
      for (var pg = 0; pg < gpuRecords.length; pg++) {
        var gpuRecord = gpuRecords[pg]
        if (String(gpuRecord.host || "") !== String(hostName)) continue
        var gpuLabel = String(gpuRecord.shortName || gpuRecord.name || "GPU").replace(/^RTX /, "")
        entries.push({ label: gpuLabel, value: gpuRecord.powerText })
        watts += Number(gpuRecord.power || 0)
      }
      entries.push({ label: "TOTAL", value: Format.formatPower(watts) })
      powerViews.push({ host: hostName, title: String(hostName).toUpperCase() + " POWER", entries: entries })
    }
    hostPowers = powerViews
    var views = parsed.workloads || ({})
    llmWorkloads = Array.isArray(views.llm) ? views.llm : []
    var media = []
    if (Array.isArray(views.image)) media = media.concat(views.image)
    if (Array.isArray(views.audio)) media = media.concat(views.audio)
    imageAudioWorkloads = media
    transcodeWorkloads = Array.isArray(views.transcode) ? views.transcode : []
    var cluster = parsed.k8s || ({})
    k8sNodes = Array.isArray(cluster.nodes) ? cluster.nodes : []
    k8sPods = Array.isArray(cluster.pods) ? cluster.pods : []
    var files = Array.isArray(parsed.models) ? parsed.models : []
    for (var f = 0; f < files.length; f++)
      files[f].sizeText = Format.formatStorage(files[f].bytes)
    modelFiles = files
    var aiSection = parsed.ai || ({})
    aiRows = Array.isArray(aiSection.rows) ? aiSection.rows : []
    var strataSection = parsed.strata || ({})
    strataRows = Array.isArray(strataSection.rows) ? strataSection.rows : []
    strataError = String(strataSection.error || "")
    gpuTotal = Number(totals.gpuTotal || 0)
    modelsLoaded = Number(totals.modelsLoaded || 0)
    modelsOnDisk = Number(totals.modelsOnDisk || 0)
    inference = totals.inference || ({})
    vramUsed = Number(totals.vramUsed || 0)
    vramTotal = Number(totals.vramTotal || 0)
    lastUpdatedAt = Date.now()
  }

  Process {
    id: pollProcess
    running: false

    stdout: StdioCollector { id: pollStdout; waitForEnd: true }
    stderr: StdioCollector { id: pollStderr; waitForEnd: true }

    onExited: function(exitCode) {
      pollWatchdog.stop()
      if (exitCode === 0) {
        root.applyPoll(pollStdout.text)
        return
      }
      root.refreshing = false
      root.initialized = true
      var detail = String(pollStderr.text || "").replace(/\s+/g, " ").trim()
      root.lastError = detail !== "" ? detail : "The miner poller exited with code " + exitCode
    }
  }

  // A poll that never exits would freeze the panel for good: the refresh guard
  // skips every later tick while the process still runs. Kill a wedged poll and
  // let the next tick start a fresh one.
  Timer {
    id: pollWatchdog
    interval: 45000
    repeat: false
    onTriggered: {
      if (pollProcess.running) {
        pollProcess.running = false
        root.refreshing = false
        root.lastError = "The miner poller took too long — retrying"
      }
    }
  }

  Timer {
    interval: root.refreshIntervalSec * 1000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // ---------------------------------------------------------------- revenue
  // Estimated PRL earnings: the pool's coins/day rate for a hashrate x the live
  // PRL price. prl-revenue does the fetching (keyless, from the same public
  // endpoints as the pool's own web calculator); this side scales the rate by
  // the CURRENT hashrate, so displayed numbers stay live between fetches.

  property var revenue: ({})
  property bool revenueInitialized: false
  property string revenueError: ""
  property real revenueUpdatedAt: 0

  readonly property real revenuePrice: Number(revenue.price || 0)
  readonly property real revenueRate: Number(revenue.rateCoinsPerHsDay || 0)
  readonly property string revenueCurrency: String(revenue.currency || "USD").toUpperCase()
  // Ready means "we have a usable rate AND price", never "the last fetch
  // succeeded". A failed refresh must not blank the earnings line: the previous
  // rate is still the best estimate we have, and it is refreshed every
  // revenueIntervalSec. Regression that produced this comment: a bad edit set
  // every timer's running=false with no working kick, so the fetch never ran
  // again and RevenueReady silently stayed false -> the whole Earnings section
  // vanished from the panel with no error anywhere. Keep the last good values
  // and surface the failure through revenueError instead of hiding the number.
  readonly property bool revenueReady: revenuePrice > 0 && revenueRate > 0

  function earningsDayCoins(hashrate) {
    return revenueRate * Number(hashrate || 0)
  }

  function earningsDayFiat(hashrate) {
    return earningsDayCoins(hashrate) * revenuePrice
  }

  function refreshRevenue() {
    if (revenueProcess.running) return
    revenueProcess.command = [
      "python3", pluginDir + "/prl-revenue",
      "--hashrate", String(Math.max(0, Math.round(totalHashrate))),
      "--currency", String(setting("revenueCurrency", "USD")),
    ]
    revenueProcess.running = true
  }

  function applyRevenue(text) {
    revenueInitialized = true
    var parsed
    try {
      parsed = JSON.parse(String(text || ""))
    } catch (error) {
      revenueError = "The earnings fetch returned something unreadable"
      return
    }
    if (parsed && parsed.error) {
      revenueError = String(parsed.error)
      console.warn("miners: revenue fetch failed:", revenueError)
      return
    }
    // Keep the last good numbers on a failed refresh rather than blanking.
    revenueError = ""
    revenue = parsed
    revenueUpdatedAt = Date.now()
    // debug, not info: this shell routes qml DEBUG/WARN to the journal but
    // never emits INFO-level qml lines.
    // Log the RATE, not a priced total: the displayed $/day is a live binding
    // over totalHashrate (earningsDayFiat(totalHashrate)), so printing a priced
    // figure here reported the hashrate at fetch time — which reads as a bug
    // when the fetch lands before the first poll and shows "$0.00/day" while
    // the panel itself is correct. Log what this fetch actually resolved.
    console.debug("miners: revenue rate loaded — "
      + revenueRate.toExponential(4) + " coins/PH/day"
      + " at PRL " + Number(parsed.price || 0).toFixed(4) + " " + revenueCurrency
      + " (priced live against the current hashrate)")
  }

  Process {
    id: revenueProcess
    running: false

    stdout: StdioCollector { id: revenueStdout; waitForEnd: true }
    stderr: StdioCollector { id: revenueStderr; waitForEnd: true }

    onExited: function(exitCode) {
      if (exitCode === 0) {
        root.applyRevenue(revenueStdout.text)
        return
      }
      root.revenueInitialized = true
      var detail = String(revenueStderr.text || "").replace(/\s+/g, " ").trim()
      root.revenueError = detail !== "" ? detail : "The earnings fetch exited with code " + exitCode
      console.warn("miners: revenue fetch failed:", root.revenueError)
    }
  }

  // WHY `running: totalHashrate > 0` and not `running: true`:
  // the rate fetch is PRICED AGAINST the fleet's hashrate. Firing it before the
  // first poll has landed computes $0.00/day, and because the interval is 600 s
  // the panel then shows a wrong number for ten minutes. Measured 2026-11-30:
  // the journal read "revenue estimate loaded — $0.00/day at PRL 1.6439" while
  // the fleet was mining ~470 TH/s, because fetch #1 raced the first poll.
  // Gate on the signal we need, then let triggeredOnStart do the work.
  Timer {
    id: revenueTimer
    interval: Math.max(60, Number(setting("revenueIntervalSec", 600))) * 1000
    running: root.totalHashrate > 0
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refreshRevenue()
  }

  // ------------------------------------------------------------- xmr revenue
  // The same idea for win-b's CPU miner: xmr-revenue probes Kryptex's XMR
  // coins/day rate + price (keyless; xmrchain chain stats as fallback); this
  // side scales the rate by the live xmrig hashrate so the row tracks the rig.

  property var xmrRevenue: ({})
  property bool xmrRevenueInitialized: false
  property string xmrRevenueError: ""

  readonly property real xmrRevenuePrice: Number(xmrRevenue.price || 0)
  readonly property real xmrRevenueRate: Number(xmrRevenue.rateCoinsPerHsDay || 0)
  readonly property string xmrRevenueCurrency: String(xmrRevenue.currency || "USD").toUpperCase()
  readonly property bool xmrRevenueReady: xmrRevenueRate > 0 && xmrRevenuePrice > 0

  readonly property real totalXmrigHashrate: {
    var sum = 0
    for (var i = 0; i < miners.length; i++) sum += Number(miners[i].xmrigHashrate || 0)
    return sum
  }

  // All-in fleet totals: PRL (the GPU fleet) + XMR (the win-b CPU miner).
  // Per-row figures stay per-coin; only the fleet totals fold together.
  readonly property real xmrDayFiat: xmrRevenueReady ? earningsDayXmrFiat(totalXmrigHashrate) : 0
  readonly property real totalDayFiat: (revenueReady ? earningsDayFiat(totalHashrate) : 0) + xmrDayFiat

  function earningsDayXmrFiat(hashrate) {
    return xmrRevenueRate * Number(hashrate || 0) * xmrRevenuePrice
  }

  function refreshXmrRevenue() {
    if (xmrRevenueProcess.running) return
    xmrRevenueProcess.command = [
      "python3", pluginDir + "/xmr-revenue",
      "--hashrate", String(Math.max(0, Math.round(totalXmrigHashrate))),
      "--currency", String(setting("revenueCurrency", "USD")),
    ]
    xmrRevenueProcess.running = true
  }

  function applyXmrRevenue(text) {
    xmrRevenueInitialized = true
    var parsed
    try {
      parsed = JSON.parse(String(text || ""))
    } catch (error) {
      xmrRevenueError = "The XMR earnings fetch returned something unreadable"
      return
    }
    if (parsed && parsed.error) {
      xmrRevenueError = String(parsed.error)
      console.warn("miners: xmr revenue fetch failed:", xmrRevenueError)
      return
    }
    xmrRevenueError = ""
    xmrRevenue = parsed
    // Rate, not a priced total — same reason as the PRL log above: the $/day is
    // a live binding over the CPU hashrate, so a priced figure logged at fetch
    // time reads as a bug when it lands before the xmrig lane reports.
    console.debug("miners: xmr revenue rate loaded — "
      + xmrRevenueRate.toExponential(4) + " coins/Hs/day"
      + " at XMR " + Number(parsed.price || 0).toFixed(2) + " " + xmrRevenueCurrency
      + " (priced live against the CPU hashrate)")
  }

  Process {
    id: xmrRevenueProcess
    running: false

    stdout: StdioCollector { id: xmrRevenueStdout; waitForEnd: true }
    stderr: StdioCollector { id: xmrRevenueStderr; waitForEnd: true }

    onExited: function(exitCode) {
      if (exitCode === 0) {
        root.applyXmrRevenue(xmrRevenueStdout.text)
        return
      }
      root.xmrRevenueInitialized = true
      var detail = String(xmrRevenueStderr.text || "").replace(/\s+/g, " ").trim()
      root.xmrRevenueError = detail !== "" ? detail : "The XMR earnings fetch exited with code " + exitCode
      console.warn("miners: xmr revenue fetch failed:", root.xmrRevenueError)
    }
  }

  Timer {
    id: xmrRevenueTimer
    interval: Math.max(60, Number(setting("revenueIntervalSec", 600))) * 1000
    // Same ordering rule as revenueTimer. XMR is priced against the CPU miner's
    // hashrate; with no xmrig lane reporting there is nothing to price yet.
    // (win-b's xmrig API was not answering :12000 at the time of writing, so
    // this deliberately stays dormant instead of publishing a $0.00 estimate.)
    running: root.totalXmrigHashrate > 0
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refreshXmrRevenue()
  }

  // ---------------------------------------------------------------- control

  // One Process per action, created from a declared component rather than
  // Qt.createQmlObject on a string, so the QML is compiled and the instance
  // is owned and destroyed properly.
  Component {
    id: actionComponent

    Process {
      id: action
      // Busy keys this action marks in flight (one for a miner action, the
      // pair for a model switch): every key settles when the helper exits.
      property var busyKeys: []
      property string label: ""
      running: false

      stdout: StdioCollector { id: actionStdout; waitForEnd: true }
      stderr: StdioCollector { id: actionStderr; waitForEnd: true }

      onExited: function(exitCode) {
        for (var k = 0; k < action.busyKeys.length; k++)
          root.markBusy(action.busyKeys[k], false)
        root.clearPending(action.busyKeys)

        var message = ""
        try {
          var parsed = JSON.parse(String(actionStdout.text || ""))
          if (parsed && parsed.ok === false) message = String(parsed.error || "")
        } catch (error) {
          if (exitCode !== 0) message = String(actionStderr.text || "").replace(/\s+/g, " ").trim()
        }

        if (exitCode !== 0 && message === "") message = "Exit " + exitCode
        if (message !== "") root.actionFailed(action.label + ": " + message)

        // A stop or start changes what the next poll should say: refresh as
        // soon as the helper exits (the k8s spec is already written), then
        // once more to catch slow pod transitions.
        settleTimer.start()
        settleAgain.restart()
        action.destroy()
      }
    }
  }

  Timer {
    id: settleTimer
    interval: 100
    repeat: false
    onTriggered: root.refresh()
  }

  // The second pass: a pod can take a few seconds to leave or become ready,
  // and the row must not look frozen in between.
  Timer {
    id: settleAgain
    interval: 4000
    repeat: false
    onTriggered: root.refresh()
  }

  function runAction(action, miner) {
    if (!miner || isBusy(miner.unit)) return
    markBusy(miner.unit, true)
    var process = actionComponent.createObject(root, {
      busyKeys: [String(miner.unit)],
      label: String(miner.host) + " " + String(miner.label),
      command: ["python3", pluginDir + "/miner-control", action, String(miner.host), String(miner.unit)]
    })
    if (!process) {
      markBusy(miner.unit, false)
      root.actionFailed("Could not start the miner control helper")
      return
    }
    process.running = true
  }

  // Pause/resume: NSSM-controlled hosts (win-b) use nssm pause/continue;
  // k3s hosts use the broker's hold/start. Both are reached through miner-control
  // with the "pause"/"resume" actions — miner-control maps them to the right
  // path per host type.
  function pause(miner) { runAction("pause", miner) }
  function resume(miner) { runAction("resume", miner) }
  // EVICT mode: pause the miner AND evict its resident model (extra RAM/VRAM).
  // Kept for scripts/MCP; the row's second control drives the resident alone.
  function evict(miner) { runAction("evict", miner) }
  // LLM load/unload: broker resident-only path. The miner's own pause/resume
  // stays on the checkbox and is not changed by these two actions.
  function llmLoad(miner) { runAction("llm-load", miner) }
  function llmUnload(miner) { runAction("llm-unload", miner) }
  // Three-mode GPU switch for a card with a resident LLM lane: mining
  // (model unloaded), co-mining (model loaded, miner yields while requests
  // run) and model (model loaded, miner held).
  function setMode(miner, target) {
    if (!miner || isBusy(miner.unit)) return
    var mode = String(target || "")
    if (mode === "") return
    markBusy(miner.unit, true)
    var process = actionComponent.createObject(root, {
      busyKeys: [String(miner.unit)],
      label: String(miner.host) + " " + String(miner.label),
      command: ["python3", pluginDir + "/miner-control", "mode", String(miner.host), String(miner.unit), mode]
    })
    if (!process) {
      markBusy(miner.unit, false)
      root.actionFailed("Could not start the miner control helper")
      return
    }
    process.running = true
  }

  // Switch mining software: `miner-control set <host> <unit> <binary>` writes
  // the new NSSM Application binary, then starts the service.
  function switchSoftware(miner) {
    if (!miner || !miner.softwareOptions || miner.softwareOptions.length === 0) return
    var options = miner.softwareOptions
    var current = miner.software || ""
    // Pick the next option after the current one, wrapping around.
    var nextIdx = -1
    for (var i = 0; i < options.length; i++) {
      if (options[i].key === current) { nextIdx = (i + 1) % options.length; break }
    }
    if (nextIdx < 0) nextIdx = 0
    var next = options[nextIdx]
    if (!next || !next.binary) return
    markBusy(miner.unit, true)
    var process = actionComponent.createObject(root, {
      busyKeys: [String(miner.unit)],
      label: String(miner.host) + " " + String(miner.label),
      command: ["python3", pluginDir + "/miner-control", "set", String(miner.host), String(miner.unit), String(next.binary)]
    })
    if (!process) {
      markBusy(miner.unit, false)
      root.actionFailed("Could not start the miner control helper")
      return
    }
    process.running = true
  }
  function toggle(miner) {
    if (!miner) return
    // Monitor-only rows (the Kryptex app rig) have no unit behind them.
    if (miner.controllable === false) return
    // The flip follows DESIRED state — the same signal the checkbox shows —
    // not live state: a managed miner that is down but not paused still reads
    // "on", so flipping it means pause; an unchecked box means resume.
    var shouldRun = miner.managed ? !miner.paused : miner.online
    if (shouldRun) pause(miner)
    else resume(miner)
  }

  // Force-release any hold on this miner's card regardless of who owns it.
  // Used when a stranded hold (borrow-art, game watch, gone owner) will not
  // clear through the normal pause/resume path.
  function forceRelease(miner) {
    if (!miner) return
    if (miner.controllable === false) return
    runAction("force-release", miner)
  }

  // ------------------------------------------------------------- AI control
  // The model servers' privilege boundary, exactly like miner-control is the
  // miners': ai-control takes one action + one workload id and resolves
  // everything else itself. A switch marks BOTH rows busy (it stops the
  // sibling and starts the target), so neither can be flipped mid-flight.

  function runAiAction(action, row, busyRows) {
    if (!row) return
    var targets = busyRows || [row]
    var keys = []
    for (var i = 0; i < targets.length; i++) keys.push("ai:" + String(targets[i].id))
    for (var k = 0; k < keys.length; k++) if (isBusy(keys[k])) return
    for (var m = 0; m < keys.length; m++) markBusy(keys[m], true)
    setPending(keys, ({ stop: "Stopping…", start: "Starting…", restart: "Restarting…",
                        switch: "Switching…" })[action] || String(action))
    var process = actionComponent.createObject(root, {
      busyKeys: keys,
      label: String(row.host) + " " + String(row.id),
      command: ["python3", pluginDir + "/ai-control", action, String(row.id)]
    })
    if (!process) {
      for (var u = 0; u < keys.length; u++) markBusy(keys[u], false)
      root.actionFailed("Could not start the AI control helper")
      return
    }
    process.running = true
  }

  function aiToggle(row) {
    if (!row) return
    if (row.controllable === false || row.state === "unknown") return
    // Same desired-state rule as the miner rows: unchecked = the user wants
    // it running, checked = it should run (flipping = stop).
    var shouldRun = row.managed ? !row.paused : row.state === "active"
    if (shouldRun) runAiAction("stop", row)
    else runAiAction("start", row)
  }

  // Model switch: ONE ai-control invocation starts the picked variant and
  // stops its sibling(s); both rows show pending until the poll settles.
  function aiSwitch(fromRow, toRow) {
    if (!fromRow || !toRow) return
    runAiAction("switch", toRow, [fromRow, toRow])
  }

  // --------------------------------------------------------- Strata control
  // The Strata hosts' privilege boundary, exactly like miner-control is the
  // miners': strata-control takes one action + one host and resolves
  // everything else itself (serve script, WMI start, port-owner stop).
  // Status rides the poller's direct HTTP probe; control goes over ssh and
  // settles on the next poll — never optimistically.

  function strataPending(host) {
    return String(pendingActions["strata:" + String(host)] || "")
  }

  function runStrataAction(action, row) {
    if (!row) return
    var key = "strata:" + String(row.host)
    if (isBusy(key)) return
    markBusy(key, true)
    setPending([key], ({ start: "Starting…", stop: "Stopping…" })[action] || String(action))
    var process = actionComponent.createObject(root, {
      busyKeys: [key],
      label: String(row.host) + " strata",
      command: ["python3", pluginDir + "/strata-control", action, String(row.host)]
    })
    if (!process) {
      markBusy(key, false)
      root.actionFailed("Could not start the Strata control helper")
      return
    }
    process.running = true
  }

  function strataToggle(row) {
    if (!row || row.controllable === false) return
    // One control per row: serving = checked (uncheck = stop), down =
    // unchecked (check = start). Stops arm first, inside the row.
    if (row.state === "up") runStrataAction("stop", row)
    else runStrataAction("start", row)
  }

  // ---------------------------------------------------------------- format
  // Formatting lives in util/format.js — these are thin wrappers so existing
  // bindings in Panel.qml/MinerRow.qml keep working.

  function formatHashrate(value) { return Format.formatHashrate(value) }
  function formatPower(value) { return Format.formatPower(value) }
  function formatAgo(timestamp) { return Format.formatAgo(timestamp) }

  // ------------------------------------------------------------------ ai fleet
  // The AI inference fleet, folded in from the ai-infra plugin: router health,
  // per-lane concurrency, in-flight seats, and GPU host readings. One process,
  // one poll, one card — the ai-infra bar widget and desktop card are gone.
  // Everything the collector needs comes from config (ai_fleet + fleet + k8s).

  property var aiFleet: ({})
  property bool aiFleetInitialized: false
  property string aiFleetError: ""
  property int aiFleetUpdatedAt: 0
  property bool aiFleetPollInFlight: false

  // Live tier: a small fast poll (router /healthz + /metrics, rolling
  // inference rates, direct engine /metrics) on an adaptive 2 s / 5 s cadence.
  // The full poll above stays on 30 s for lanes, origins, VM, k8s and GPUs.
  // ai-fleet.py serves both tiers from a shared cache, so every bar instance
  // on a multi-monitor desktop shares one collection.
  property var aiLive: ({})
  property bool aiLiveInitialized: false
  property string aiLiveError: ""
  property real aiLiveUpdatedAt: 0
  property bool aiLivePollInFlight: false

  readonly property var aiRouter: {
    var live = root.aiLive ? root.aiLive.router : null
    if (live && live.ok === true) return live
    return root.aiFleet.router || ({})
  }
  readonly property var aiLanes: aiFleet.lanes || []
  readonly property var aiVm: {
    var vm = aiFleet ? aiFleet.vm : null
    return vm && typeof vm === "object" ? vm : ({})
  }
  readonly property bool aiVmOk: root.aiVm.ok === true
  readonly property var laneRows: Model.laneRows(root.aiFleet)
  readonly property string laneSummaryText: Model.laneSummaryText(root.laneRows)
  readonly property var aiMetrics: aiRouter.metrics || ({})
  readonly property var aiInference: {
    var live = root.aiLive ? root.aiLive.inference : null
    if (live && live.ok === true) return live
    var inf = aiFleet ? aiFleet.inference : null
    return inf && typeof inf === "object" ? inf : ({})
  }
  readonly property var aiEngines: {
    var live = root.aiLive ? root.aiLive.engines : null
    if (Array.isArray(live) && live.length > 0) return live
    return root.aiFleet && Array.isArray(root.aiFleet.engines) ? root.aiFleet.engines : []
  }
  // Busy means in-flight requests or an engine with running/queued work; the
  // live timer uses it to pick 2 s (busy) or 5 s (idle).
  readonly property bool aiBusy: {
    var active = (root.aiInference || ({})).active || ({})
    if (Number(active.requests || 0) > 0 || Number(active.admissionActive || 0) > 0) return true
    var engines = root.aiEngines || []
    for (var i = 0; i < engines.length; i++) {
      var live = engines[i] && engines[i].live ? engines[i].live : ({})
      if (Number(live.running || 0) > 0 || Number(live.queued || 0) > 0) return true
    }
    return false
  }
  readonly property int aiLiveIntervalMs: root.aiBusy ? 2000 : 5000
  readonly property var aiInferenceSessions: {
    var inf = root.aiInference
    return inf && Array.isArray(inf.sessions) ? inf.sessions : []
  }
  readonly property bool aiInferenceOk: root.aiInference.ok === true
  readonly property var aiOrigins: {
    var origins = aiFleet.origins || ({})
    return Array.isArray(origins.entries) ? origins.entries : []
  }
  readonly property var aiActiveOrigins: {
    var origins = aiFleet.origins || ({})
    return Array.isArray(origins.active) ? origins.active : []
  }
  readonly property int aiActiveOriginCount: Number((aiFleet.origins || ({})).activeRequestCount || 0)
  readonly property string aiOriginSummary: {
    var origins = aiFleet.origins || ({})
    if (origins.ok !== true) return ""
    var n = root.aiOrigins.length
    return n + " source" + (n === 1 ? "" : "s")
  }
  readonly property int aiActiveRequests: Number(aiMetrics.activeRequests || 0)
  readonly property int aiAdmissionActive: Number(aiMetrics.admissionActive || 0)
  readonly property int aiAdmissionWaiting: Number(aiMetrics.admissionWaiting || 0)
  readonly property int aiLanesOnline: {
    var n = 0
    for (var i = 0; i < aiLanes.length; i++) {
      var lane = aiLanes[i]
      if (lane.available === true || (lane.available === undefined && lane.healthy === true)) n++
    }
    return n
  }

  function refreshAiFleet() {
    root.aiFleetPollInFlight = true
    aiFleetWatchdog.restart()
    aiFleetProcess.running = true
  }

  function applyAiFleet(text) {
    root.aiFleetPollInFlight = false
    aiFleetWatchdog.stop()
    root.aiFleetInitialized = true
    root.aiFleetError = ""
    try {
      var parsed = JSON.parse(String(text))
      root.aiFleet = parsed
      root.aiFleetUpdatedAt = Date.now()
      if (parsed.error) {
        root.aiFleetError = String(parsed.error)
        console.warn("miners: ai fleet collector failed:", root.aiFleetError)
      }
    } catch (error) {
      root.aiFleetError = "ai fleet: " + error
      console.warn("miners: ai fleet parse failed:", root.aiFleetError)
    }
  }

  function refreshAiFleetLive() {
    if (aiFleetLiveProcess.running) return
    root.aiLivePollInFlight = true
    aiFleetLiveWatchdog.restart()
    aiFleetLiveProcess.running = true
  }

  function applyAiFleetLive(text) {
    root.aiLivePollInFlight = false
    aiFleetLiveWatchdog.stop()
    root.aiLiveInitialized = true
    root.aiLiveError = ""
    try {
      var parsed = JSON.parse(String(text))
      if (parsed && parsed.error) {
        root.aiLiveError = String(parsed.error)
        console.warn("miners: ai fleet live collector failed:", root.aiLiveError)
      }
      root.aiLive = parsed
      root.aiLiveUpdatedAt = Date.now()
    } catch (error) {
      root.aiLiveError = "ai fleet live: " + error
      console.warn("miners: ai fleet live parse failed:", root.aiLiveError)
    }
  }

  Process {
    id: aiFleetProcess
    running: false
    command: ["python3", pluginDir + "/ai-fleet.py"]
    stdout: StdioCollector { id: aiFleetStdout; waitForEnd: true }
    stderr: StdioCollector { id: aiFleetStderr; waitForEnd: true }

    onExited: function(exitCode) {
      root.aiFleetPollInFlight = false
      aiFleetWatchdog.stop()
      if (exitCode === 0) {
        root.applyAiFleet(aiFleetStdout.text)
        return
      }
      root.aiFleetInitialized = true
      var detail = String(aiFleetStderr.text || "").replace(/\s+/g, " ").trim()
      root.aiFleetError = detail !== "" ? detail : "ai-fleet exited with code " + exitCode
      console.warn("miners: ai fleet fetch failed:", root.aiFleetError)
    }
  }

  // Watchdog: the collector can hang on an unreachable host; never leave the
  // in-flight flag stuck.
  Timer {
    id: aiFleetWatchdog
    interval: 120000
    repeat: false
    onTriggered: root.aiFleetPollInFlight = false
  }

  Timer {
    id: aiFleetTimer
    interval: 30000
    running: true
    repeat: true
    onTriggered: {
      if (root.aiFleetPollInFlight) return
      root.refreshAiFleet()
    }
  }

  // Fast tier: only the live subset, served from the shared cache. Interval
  // follows aiBusy so an idle fleet stays at 5 s and active inference at 2 s.
  Process {
    id: aiFleetLiveProcess
    running: false
    command: ["python3", pluginDir + "/ai-fleet.py", "--live"]
    stdout: StdioCollector { id: aiFleetLiveStdout; waitForEnd: true }
    stderr: StdioCollector { id: aiFleetLiveStderr; waitForEnd: true }

    onExited: function(exitCode) {
      root.aiLivePollInFlight = false
      aiFleetLiveWatchdog.stop()
      if (exitCode === 0) {
        root.applyAiFleetLive(aiFleetLiveStdout.text)
        return
      }
      root.aiLiveInitialized = true
      var detail = String(aiFleetLiveStderr.text || "").replace(/\s+/g, " ").trim()
      root.aiLiveError = detail !== "" ? detail : "ai-fleet --live exited with code " + exitCode
      console.warn("miners: ai fleet live fetch failed:", root.aiLiveError)
    }
  }

  Timer {
    id: aiFleetLiveWatchdog
    interval: 15000
    repeat: false
    onTriggered: root.aiLivePollInFlight = false
  }

  Timer {
    id: aiFleetLiveTimer
    interval: root.aiLiveIntervalMs
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: {
      if (root.aiLivePollInFlight) return
      root.refreshAiFleetLive()
    }
  }

  Component.onCompleted: {
    refresh()
    refreshAiFleet()
  }
}