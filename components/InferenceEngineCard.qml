pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../util/format.js" as Format

// Inference engine card: direct /metrics detail for one configured engine
// (Tundra-compatible JSON). The compact card shows the live decode aggregate
// across active slots (or the prefill rate while reading a prompt), a rolling
// decode history, slot occupancy and per-slot rates, plus one row of
// Requests, Reuse, GPU and VRAM. Hover shows the rest of the allowlisted
// payload (product, hardware, engine config, cache, every slot, recent
// requests). Motion is limited to the live pulse and value transitions; all
// durations go through Style.duration and loops stop under reduce-motion.
Item {
  id: root

  property var engine: null
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  // Compact single-row mode for the multi-engine shelf (one engine per GPU).
  property bool compact: false

  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property var eng: root.engine || ({})
  readonly property bool ok: root.eng.ok === true
  readonly property var live: root.eng.live && typeof root.eng.live === "object" ? root.eng.live : ({})
  readonly property var totals: root.eng.totals && typeof root.eng.totals === "object" ? root.eng.totals : ({})
  readonly property var hw: root.eng.hardware && typeof root.eng.hardware === "object" ? root.eng.hardware : ({})
  readonly property var cache: root.eng.cache && typeof root.eng.cache === "object" ? root.eng.cache : ({})
  readonly property var spec: root.eng.engine && typeof root.eng.engine === "object" ? root.eng.engine : ({})
  readonly property var history: root.eng.history && typeof root.eng.history === "object" ? root.eng.history : ({})
  readonly property var slots: root.ok ? root.toList(root.eng.slots) : []
  readonly property var recent: root.ok ? root.toList(root.eng.recent) : []
  readonly property string stateKey: String(root.live.state || (root.ok ? "unknown" : "unreachable")).toLowerCase()
  readonly property real running: Math.max(0, Number(root.live.running || 0))
  readonly property real parallel: Math.max(0, Number(root.live.parallel || root.slots.length || 0))
  readonly property real load: root.parallel > 0 ? Math.max(0, Math.min(1, root.running / root.parallel)) : 0
  readonly property real tokSNow: Number(root.live.tokS || 0)
  readonly property real tokSMean: Number(root.live.tokSMean || 0)
  readonly property real prefillMean: {
    var v = root.num(root.live.prefillTokSMean)
    return v !== null && v > 0 ? v : 0
  }
  // Tundra leaves live.tok_s and live.tok_s_mean null while the newest
  // request reads its prompt, even when older slots still decode. Sum the
  // decoding slots so the hero stays live across that phase.
  readonly property real slotTokS: {
    var total = 0
    for (var i = 0; i < root.slots.length; i++) {
      var s = root.slots[i]
      if (String(s.state || "") !== "decoding") continue
      var rate = root.num(s.tokS)
      if (rate !== null && rate > 0) total += rate
    }
    return total
  }
  readonly property real decodeNow: root.tokSNow > 0 ? root.tokSNow : root.slotTokS
  readonly property bool prefillHero: root.ok && root.decodeNow <= 0 && root.prefillMean > 0
  readonly property string decodeSource: root.tokSNow > 0 ? "sum of active slots"
    : (root.slotTokS > 0 ? "decoding slot sum" : "")
  readonly property real tokSPrimary: root.decodeNow > 0 ? root.decodeNow
    : (root.prefillHero ? root.prefillMean : root.tokSMean)
  readonly property bool active: root.ok && (root.running > 0 || root.decodeNow > 0
    || root.prefillMean > 0 || root.stateKey === "generating" || root.stateKey === "reading")
  readonly property string toneKey: !root.ok ? "urgent" : (root.active ? "accent" : "muted")
  readonly property color toneColor: root.toneKey === "accent" ? root.accent
    : (root.toneKey === "urgent" ? root.urgent : root.dim)
  readonly property string stateLabel: !root.ok ? "unreachable" : root.stateKey
  readonly property string displayName: root.ok ? String(root.eng.name || "engine")
    : String(root.eng.name || root.eng.url || "engine")
  readonly property string laneName: String(root.eng.lane || "")
  readonly property string modelName: String(root.eng.model || (root.spec ? root.spec.model : "") || "")
  readonly property string productLine: {
    if (!root.ok) return String(root.eng.url || "")
    var bits = []
    if (String(root.eng.product || "") !== "") bits.push(String(root.eng.product))
    if (String(root.eng.productVersion || "") !== "") bits.push("v" + String(root.eng.productVersion))
    if (root.modelName !== "") bits.push(root.modelName)
    return bits.join("  ·  ")
  }
  readonly property bool liveMotion: Style.duration(1) > 0
  readonly property var historyBars: {
    var values = root.toList(root.history ? root.history.tokS : null)
    if (values.length > 24) values = values.slice(values.length - 24)
    var out = []
    for (var i = 0; i < values.length; i++) {
      var v = root.num(values[i])
      out.push({ value: v !== null && v > 0 ? v : 0 })
    }
    return out
  }
  readonly property real historyMax: {
    var peak = 0
    for (var i = 0; i < root.historyBars.length; i++) {
      if (root.historyBars[i].value > peak) peak = root.historyBars[i].value
    }
    return peak > 0 ? peak : 1
  }
  readonly property string decodeValue: {
    if (!root.ok) return "—"
    if (root.tokSPrimary > 0) return Format.formatRate(root.tokSPrimary) + " tok/s"
    if (root.active) return "—"
    return "0 tok/s"
  }
  readonly property string decodeSub: {
    if (!root.ok) return "engine metrics unavailable"
    if (root.decodeNow > 0) {
      return "slot aggregate" + (root.tokSMean > 0 ? "  ·  request avg " + Format.formatRate(root.tokSMean) : "")
    }
    if (root.prefillHero) return "prefill  ·  reading the prompt"
    if (root.tokSMean > 0) return "request avg since first token"
    if (root.stateKey === "reading") return "reading the prompt"
    if (root.active) return "warming up"
    return "idle"
  }

  // Single-row fallback for the multi-engine list: state, model, slot use and
  // queue on one caption line, live decode rate on the right.
  readonly property string compactSub: {
    if (!root.ok) return String(root.eng.error || "engine metrics unavailable")
    var bits = [root.stateLabel]
    if (root.modelName !== "") bits.push(root.modelName)
    if (root.parallel > 0) bits.push(root.running + "/" + root.parallel + " slots")
    var queued = Math.round(Number(root.live.queued || 0))
    if (queued > 0) bits.push("queue " + queued)
    return bits.join("  ·  ")
  }
  readonly property string compactRightSub: {
    if (!root.ok) return "down"
    if (!root.active) return "idle"
    if (root.decodeNow > 0) return "decode"
    if (root.prefillHero) return "prefill"
    if (root.tokSMean > 0) return "request avg"
    return "active"
  }
  // Built only while hovered so polls do not format the full payload.
  readonly property string tipText: hover.containsMouse ? root.buildTooltip() : ""

  function num(value) {
    if (value === null || value === undefined || value === "") return null
    var n = Number(value)
    return isFinite(n) ? n : null
  }

  // Repeater wraps object modelData, and nested lists can arrive as array-like
  // wrappers where Array.isArray() is false. Normalize to a real JS array once.
  function toList(value) {
    if (value === null || value === undefined) return []
    if (Array.isArray(value)) return value
    if (typeof value === "object" && typeof value.length === "number") {
      var out = []
      for (var i = 0; i < value.length; i++) out.push(value[i])
      return out
    }
    return []
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  function clampText(value, limit) {
    var s = String(value === null || value === undefined ? "" : value)
    return s.length > limit ? s.slice(0, limit - 1) + "…" : s
  }

  function pctText(part, total) {
    var a = root.num(part)
    var b = root.num(total)
    if (a === null || b === null || b <= 0) return "—"
    return (a / b * 100).toFixed(1) + "%"
  }

  function promptText() {
    var v = root.num(root.totals.promptTokens)
    return v === null ? "—" : Format.formatTokens(v) + " prompt"
  }

  function reuseText() {
    return root.pctText(root.totals.reused, root.totals.promptTokens)
  }

  function reuseSub() {
    var v = root.num(root.totals.reused)
    return v === null ? "" : Format.formatTokens(v) + " reused"
  }

  function decodeMeanText() {
    var out = root.num(root.totals.outputTokens)
    var ms = root.num(root.totals.decodeMs)
    if (out === null || ms === null || ms <= 0) return ""
    return "avg " + Format.formatRate(out / (ms / 1000))
  }

  function draftsText() {
    return root.ok ? root.pctText(root.totals.draftsAccepted, root.totals.draftsOffered) : "—"
  }

  function gpuText() {
    var util = root.num(root.hw.gpuUtil)
    return util === null ? "—" : Math.round(util) + "%"
  }

  function gpuSub() {
    var bits = []
    var temp = root.num(root.hw.gpuTemp)
    if (temp !== null && temp > 0) bits.push(Format.formatTemp(temp))
    var power = root.num(root.hw.gpuPower)
    if (power !== null && power > 0) bits.push(Format.formatPower(power))
    return bits.join("  ·  ")
  }

  function vramText() {
    var used = root.num(root.hw.gpuMemUsed)
    return used === null ? "—" : Format.formatStorage(used)
  }

  function vramSub() {
    var total = root.num(root.hw.gpuMemTotal)
    if (total === null || total <= 0) return ""
    var used = root.num(root.hw.gpuMemUsed) || 0
    var free = Math.max(0, total - used)
    return Format.formatStorage(free) + " free"
  }

  function slotLine() {
    if (!root.ok) return ""
    var parts = []
    for (var i = 0; i < root.slots.length && parts.length < 8; i++) {
      var s = root.slots[i]
      var state = String(s.state || "")
      if (state === "decoding" || state === "reading") {
        var rate = root.num(s.tokS)
        parts.push("S" + String(s.slot) + " " + (rate === null ? state : Format.formatRate(rate)))
      }
    }
    if (parts.length === 0) {
      if (root.slots.length > 0) return "no active slots"
      return root.parallel > 0 ? String(root.parallel) + " slot capacity" : ""
    }
    return parts.join("  ·  ")
  }

  function recentLine(row) {
    if (!row) return ""
    var bits = []
    var t = root.num(row.time)
    bits.push(t !== null && t > 0 ? Format.formatAgo(t * 1000) : "—")
    if (String(row.finish || "") !== "") bits.push(String(row.finish))
    var out = root.num(row.outputTokens)
    if (out !== null) bits.push(Math.round(out) + " out")
    var rate = root.num(row.decodeTokS)
    if (rate !== null && rate > 0) bits.push(Format.formatRate(rate) + " tok/s")
    var ttft = root.num(row.firstEngineTokenS)
    if (ttft !== null) bits.push("ttft " + Format.formatSeconds(ttft))
    var prompt = root.num(row.promptTokens)
    var reused = root.num(row.reused)
    if (prompt !== null && reused !== null && prompt > 0) bits.push((reused / prompt * 100).toFixed(0) + "% reuse")
    return bits.join("  ·  ")
  }

  function slotTipLine(s) {
    var bits = ["slot " + String(s.slot), String(s.state || "unknown")]
    var rate = root.num(s.tokS)
    if (rate !== null) bits.push(Format.formatRate(rate) + " tok/s")
    var gen = root.num(s.generated)
    if (gen !== null) bits.push(Math.round(gen) + " gen")
    var elapsed = root.num(s.elapsedS)
    if (elapsed !== null) bits.push(Format.formatSeconds(elapsed))
    var prompt = root.num(s.promptTokens)
    if (prompt !== null) bits.push(Format.formatTokens(prompt) + " prompt")
    var held = root.num(s.heldTokens)
    if (held !== null) bits.push(Format.formatTokens(held) + " held")
    return bits.join(" · ")
  }

  function buildTooltip() {
    if (!root.eng || Object.keys(root.eng).length === 0) return ""
    var lines = []
    var title = root.displayName + (root.laneName !== "" ? "  ·  lane " + root.laneName : "")
    lines.push(title)
    if (!root.ok) {
      lines.push("endpoint: " + String(root.eng.url || ""))
      lines.push("error: " + String(root.eng.error || "unavailable"))
      return lines.join("\n")
    }
    if (root.productLine !== "") lines.push(root.productLine)
    lines.push("state " + root.stateLabel + (String(root.live.phase || "") !== "" ? " (" + String(root.live.phase) + ")" : "")
      + "  ·  slots " + root.running + "/" + root.parallel
      + "  ·  queue " + Math.round(Number(root.live.queued || 0))
      + "  ·  waiting " + Math.round(Number(root.live.waiting || 0))
      + "  ·  admitting " + Math.round(Number(root.live.admitting || 0))
      + "  ·  outside " + Math.round(Number(root.live.outsideSlots || 0)))
    lines.push("decode now " + Format.formatRate(root.decodeNow) + " tok/s"
      + (root.decodeSource !== "" ? " (" + root.decodeSource + ")" : "")
      + "  ·  request avg " + Format.formatRate(root.tokSMean) + " tok/s since first token"
      + "  ·  window " + (root.num(root.live.tokSWindowS) === null ? "—" : Format.formatSeconds(Number(root.live.tokSWindowS)))
      + "  ·  prefill " + Format.formatRate(root.prefillMean) + " tok/s")
    if (root.tokSNow > 0 || root.active) {
      lines.push("current: " + String(root.live.generated || 0) + "/" + String(root.live.maxTokens || 0) + " gen"
        + "  ·  prompt " + Format.formatTokens(Number(root.live.promptTokens || 0))
        + "  ·  reused " + Format.formatTokens(Number(root.live.reused || 0))
        + "  ·  elapsed " + Format.formatSeconds(Number(root.live.elapsedS || 0)))
    }
    lines.push("totals: " + String(root.totals.requests || 0) + " req"
      + "  ·  prompt " + Format.formatTokens(Number(root.totals.promptTokens || 0))
      + "  ·  reused " + Format.formatTokens(Number(root.totals.reused || 0)) + " (" + root.reuseText() + ")"
      + "  ·  output " + Format.formatTokens(Number(root.totals.outputTokens || 0))
      + (root.decodeMeanText() !== "" ? " (" + root.decodeMeanText() + ")" : ""))
    lines.push("drafts " + String(root.totals.draftsAccepted || 0) + "/" + String(root.totals.draftsOffered || 0) + " (" + root.draftsText() + ")"
      + "  ·  tool missing " + String(root.totals.toolCallsMissingRequired || 0)
      + "  ·  wrapup " + Format.formatSeconds(Number(root.totals.wrapupMs || 0) / 1000)
      + "  ·  prompt " + Format.formatSeconds(Number(root.totals.promptMs || 0) / 1000)
      + "  ·  decode " + Format.formatSeconds(Number(root.totals.decodeMs || 0) / 1000))
    var hwBits = []
    var gu = root.num(root.hw.gpuUtil)
    if (gu !== null) hwBits.push("GPU " + Math.round(gu) + "%")
    var gt = root.num(root.hw.gpuTemp)
    if (gt !== null) hwBits.push(Format.formatTemp(gt))
    var gp = root.num(root.hw.gpuPower)
    if (gp !== null) hwBits.push(Format.formatPower(gp) + (root.num(root.hw.gpuPowerLimit) !== null ? "/" + Format.formatPower(Number(root.hw.gpuPowerLimit)) : ""))
    if (root.num(root.hw.gpuMemUsed) !== null) hwBits.push("VRAM " + root.vramText() + " " + root.vramSub())
    var pcieGen = root.num(root.hw.gpuPcieGen)
    var pcieWidth = root.num(root.hw.gpuPcieWidth)
    if (pcieGen !== null || pcieWidth !== null) {
      hwBits.push("PCIe " + (pcieGen === null ? "gen?" : "gen" + Math.round(pcieGen)) + (pcieWidth === null ? "" : " x" + Math.round(pcieWidth)))
    }
    var rx = root.num(root.hw.gpuPcieRxMb)
    var tx = root.num(root.hw.gpuPcieTxMb)
    if (rx !== null || tx !== null) hwBits.push("rx/tx " + (rx === null ? "—" : rx.toFixed(0) + "MB") + "/" + (tx === null ? "—" : tx.toFixed(0) + "MB"))
    lines.push(hwBits.join("  ·  "))
    var hostBits = []
    var cpu = root.num(root.hw.cpu)
    if (cpu !== null) hostBits.push("CPU " + cpu.toFixed(1) + "%")
    var ru = root.num(root.hw.ramUsed)
    var rt = root.num(root.hw.ramTotal)
    if (ru !== null && rt !== null) hostBits.push("RAM " + Format.formatStorage(ru) + " / " + Format.formatStorage(rt))
    var dr = root.num(root.hw.diskReadMb)
    var dw = root.num(root.hw.diskWriteMb)
    if (dr !== null || dw !== null) hostBits.push("disk r/w " + (dr === null ? "—" : dr.toFixed(1)) + "/" + (dw === null ? "—" : dw.toFixed(1)) + " MB")
    if (root.productLine !== "") hostBits.push(root.productLine)
    lines.push(hostBits.join("  ·  "))
    if (String(root.hw.gpuName || "") !== "" || String(root.hw.cpuName || "") !== "") {
      lines.push("hardware: " + [String(root.hw.gpuName || ""), String(root.hw.cpuName || ""),
        (root.num(root.hw.cores) !== null ? Math.round(Number(root.hw.cores)) + "c/" + Math.round(Number(root.hw.threads || 0)) + "t" : "")].filter(function(x) { return x !== "" }).join("  ·  "))
    }
    var specBits = []
    var maxCtx = root.num(root.spec.maxContext)
    if (maxCtx !== null) specBits.push("max ctx " + Format.formatTokens(maxCtx))
    if (String(root.spec.kv || "") !== "") specBits.push("kv " + String(root.spec.kv) + (root.num(root.spec.kvResident) !== null ? " (" + Format.formatTokens(Number(root.spec.kvResident)) + ")" : ""))
    var experts = root.num(root.spec.experts)
    if (experts !== null) specBits.push("experts " + Format.formatTokens(experts) + (root.num(root.spec.expertSlots) !== null ? "/" + Format.formatTokens(Number(root.spec.expertSlots)) + " slots" : ""))
    if (root.num(root.spec.batchSlots) !== null) specBits.push("batch " + Math.round(Number(root.spec.batchSlots)) + (root.num(root.spec.batchGroups) !== null ? "x" + Math.round(Number(root.spec.batchGroups)) : ""))
    if (root.num(root.spec.prefillStages) !== null) specBits.push("prefill stages " + Math.round(Number(root.spec.prefillStages)) + " cap " + Math.round(Number(root.spec.prefillCap || 0)))
    if (root.num(root.spec.poolWorkers) !== null) specBits.push("workers " + Math.round(Number(root.spec.poolWorkers)))
    if (root.num(root.spec.expertCacheMib) !== null) specBits.push("expert cache " + Math.round(Number(root.spec.expertCacheMib)) + " MiB")
    if (root.num(root.spec.lookup) !== null) specBits.push("lookup " + Math.round(Number(root.spec.lookup)))
    if (root.num(root.spec.slotCache) !== null) specBits.push("slot cache " + Math.round(Number(root.spec.slotCache)))
    if (String(root.spec.drafting || "") !== "") specBits.push("draft " + String(root.spec.drafting))
    if (root.num(root.spec.mtpMax) !== null) specBits.push("mtp " + Math.round(Number(root.spec.mtpMax)))
    if (root.num(root.spec.vramFreeMib) !== null) specBits.push("vram free " + Math.round(Number(root.spec.vramFreeMib)) + " MiB")
    if (String(root.spec.cvec || "") !== "") specBits.push("cvec " + String(root.spec.cvec))
    if (specBits.length > 0) lines.push("engine: " + specBits.join("  ·  "))
    var cacheBits = []
    if (typeof root.cache.enabled === "boolean") cacheBits.push(root.cache.enabled ? "conversation cache on" : "conversation cache off")
    if (root.num(root.cache.slots) !== null) cacheBits.push(Math.round(Number(root.cache.slots)) + " slots")
    if (root.num(root.cache.requests) !== null) cacheBits.push(String(Math.round(Number(root.cache.requests))) + " req")
    if (root.num(root.cache.requestsReused) !== null) cacheBits.push(String(Math.round(Number(root.cache.requestsReused))) + " reused")
    if (root.num(root.cache.reusedTokens) !== null) cacheBits.push(Format.formatTokens(Number(root.cache.reusedTokens)) + " reused tok")
    if (root.num(root.cache.budgetMib) !== null) cacheBits.push("budget " + Math.round(Number(root.cache.budgetMib)) + " MiB")
    if (root.num(root.cache.diskFiles) !== null) cacheBits.push("disk " + Math.round(Number(root.cache.diskFiles)) + " files/" + (root.num(root.cache.diskMib) === null ? "—" : Number(root.cache.diskMib).toFixed(0)) + " MiB")
    if (root.num(root.cache.evictions) !== null) cacheBits.push("evictions " + Math.round(Number(root.cache.evictions)))
    if (cacheBits.length > 0) lines.push("cache: " + cacheBits.join("  ·  "))
    for (var i = 0; i < root.slots.length; i++) lines.push(root.slotTipLine(root.slots[i]))
    for (var j = 0; j < root.recent.length; j++) lines.push("recent " + root.recentLine(root.recent[j]))
    if (String(root.eng.url || "") !== "") lines.push("source: " + String(root.eng.url))
    return lines.join("\n")
  }

  implicitHeight: root.compact ? compactLayout.implicitHeight + Style.space(12)
    : layout.implicitHeight + Style.space(16)

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(2)
    color: root.alpha(root.foreground, root.ok ? (root.active ? 0.055 : 0.032) : 0.022)
    borderSpec: root.ok ? Border.none() : Border.flat(root.alpha(root.urgent, 0.28), 1)
    Behavior on color { ColorAnimation { duration: Style.duration(180) } }
  }

  Column {
    id: layout
    visible: !root.compact
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(11)
    anchors.rightMargin: Style.space(11)
    spacing: Style.space(6)

    Item {
      width: parent.width
      implicitHeight: Math.max(engineTag.height, nameText.implicitHeight, stateText.implicitHeight, pulseWrap.height)

      Item {
        id: pulseWrap
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(8)
        height: width

        Rectangle {
          id: pulseRing
          anchors.centerIn: parent
          width: parent.width
          height: width
          radius: width / 2
          color: root.alpha(root.toneColor, 0.30)
          visible: root.active && root.liveMotion
          SequentialAnimation on scale {
            running: root.active && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.75; to: 2.05; duration: Style.duration(1700); easing.type: Easing.OutCubic }
            NumberAnimation { from: 2.05; to: 0.75; duration: Style.duration(1) }
          }
          SequentialAnimation on opacity {
            running: root.active && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.5; to: 0.0; duration: Style.duration(1700); easing.type: Easing.OutCubic }
          }
        }

        Rectangle {
          id: statusDot
          anchors.centerIn: parent
          width: Style.space(6)
          height: width
          radius: width / 2
          color: root.toneColor
          Behavior on color { ColorAnimation { duration: Style.duration(180) } }
        }
      }

      BorderSurface {
        id: engineTag
        anchors.left: pulseWrap.right
        anchors.leftMargin: Style.space(6)
        anchors.verticalCenter: parent.verticalCenter
        width: engineTagLabel.implicitWidth + Style.space(10)
        height: engineTagLabel.implicitHeight + Style.space(3)
        radius: Style.cornerRadius
        color: root.alpha(root.toneColor, 0.14)
        borderSpec: Border.none()

        Text {
          id: engineTagLabel
          anchors.centerIn: parent
          text: "ENGINE"
          color: root.toneColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      Text {
        id: stateText
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.stateLabel
        color: root.toneColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Text {
        id: nameText
        anchors.left: engineTag.right
        anchors.leftMargin: Style.space(7)
        anchors.right: stateText.left
        anchors.rightMargin: Style.space(6)
        anchors.verticalCenter: parent.verticalCenter
        text: root.displayName + (root.laneName !== "" ? "  ·  " + root.laneName : "")
        color: root.ok ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Text {
      visible: root.productLine !== "" && root.ok
      width: parent.width
      text: root.productLine
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: !root.ok
      width: parent.width
      text: root.ok ? "" : "metrics error: " + clampText(root.eng.error || "unavailable", 120)
      color: root.urgent
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      visible: root.ok
      width: parent.width
      implicitHeight: Math.max(heroColumn.implicitHeight, sparkColumn.implicitHeight)

      Column {
        id: heroColumn
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Math.max(0, parent.width - sparkColumn.width - Style.space(12))

        Text {
          text: root.decodeValue
          color: root.ok ? root.accent : root.dim
          font.family: root.fontFamily
          font.pixelSize: Math.round(Style.font.body * 1.2)
          font.bold: true
          textFormat: Text.PlainText
        }

        Text {
          width: parent.width
          text: root.decodeSub
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }

      Column {
        id: sparkColumn
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: Math.min(Style.space(196), parent.width * 0.46)
        spacing: Style.space(3)

        Text {
          width: parent.width
          text: "DECODE HISTORY"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          font.letterSpacing: 1.1
          horizontalAlignment: Text.AlignRight
          textFormat: Text.PlainText
        }

        Item {
          width: parent.width
          height: Style.space(28)

          Row {
            id: sparkRow
            anchors.fill: parent
            spacing: 1
            readonly property int count: root.historyBars.length
            readonly property real barWidth: count > 0
              ? Math.max(1, (width - spacing * Math.max(0, count - 1)) / count) : 1

            Repeater {
              // Index-keyed and animation-free: a live tick redraws the 24
              // bars in place instead of rebuilding delegates and animating
              // height (layout) on the GUI thread every two seconds.
              model: root.historyBars.length

              Item {
                id: sparkSlot
                required property int index
                readonly property var bar: root.historyBars[index] || ({})

                width: sparkRow.barWidth
                height: sparkRow.height

                Rectangle {
                  anchors.bottom: parent.bottom
                  width: parent.width
                  height: Math.max(Style.space(1), parent.height * (Number(sparkSlot.bar.value || 0) / root.historyMax))
                  radius: Math.min(1, width / 2)
                  color: sparkSlot.index === root.historyBars.length - 1
                    ? root.accent
                    : root.alpha(root.accent, root.ok ? 0.55 : 0.18)
                }
              }
            }
          }

          Rectangle {
            visible: root.historyBars.length === 0
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: root.alpha(root.foreground, 0.10)
          }
        }
      }
    }

    Item {
      visible: root.ok
      width: parent.width
      implicitHeight: occupancyColumn.implicitHeight

      Column {
        id: occupancyColumn
        width: parent.width
        spacing: Style.space(3)

        Item {
          width: parent.width
          implicitHeight: Math.max(slotCountText.implicitHeight, queueText.implicitHeight)

          Text {
            id: slotCountText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: "SLOTS  " + Math.round(root.running) + " / " + Math.round(root.parallel)
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            font.letterSpacing: 1.0
            textFormat: Text.PlainText
          }

          Text {
            id: queueText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: (root.num(root.live.queued) !== null ? "queue " + Math.round(Number(root.live.queued)) : "queue —")
              + (!root.prefillHero && root.prefillMean > 0 ? "  ·  prefill " + Format.formatRate(root.prefillMean) + " tok/s" : "")
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            textFormat: Text.PlainText
          }
        }

        Rectangle {
          id: occupancyTrack
          width: parent.width
          height: Style.space(4)
          radius: height / 2
          color: root.alpha(root.foreground, 0.09)

          Rectangle {
            // Scaled from the left so the fill animates on the render thread
            // instead of relaying out the track every frame.
            anchors.left: parent.left
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            width: occupancyTrack.width
            radius: height / 2
            transformOrigin: Item.Left
            scale: root.parallel > 0 ? Math.max(0, Math.min(1, root.load)) : 0
            visible: root.parallel > 0 && root.load > 0
            color: root.active ? root.accent : root.alpha(root.foreground, 0.30)
            Behavior on scale { NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } }
            Behavior on color { ColorAnimation { duration: Style.duration(220) } }
          }
        }

        Text {
          visible: root.slotLine() !== ""
          width: parent.width
          text: root.slotLine()
          color: root.active ? root.foreground : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }
    }

    Row {
      id: hudRow
      visible: root.ok
      width: parent.width
      spacing: 0
      readonly property real cellWidth: Math.max(0, Math.floor((width - 3) / 4))

      StatCell {
        width: hudRow.cellWidth
        label: "Requests"
        value: root.ok && root.num(root.totals.requests) !== null ? String(Math.round(Number(root.totals.requests))) : "—"
        sub: root.ok ? root.promptText() : ""
        foreground: root.foreground
        fontFamily: root.fontFamily
      }

      Rectangle {
        width: 1
        height: Style.space(24)
        anchors.verticalCenter: parent.verticalCenter
        color: root.alpha(root.foreground, 0.07)
      }

      StatCell {
        width: hudRow.cellWidth
        label: "Reuse"
        value: root.ok ? root.reuseText() : "—"
        sub: root.ok ? root.reuseSub() : ""
        foreground: root.foreground
        valueColor: root.ok ? root.accent : root.foreground
        fontFamily: root.fontFamily
      }

      Rectangle {
        width: 1
        height: Style.space(24)
        anchors.verticalCenter: parent.verticalCenter
        color: root.alpha(root.foreground, 0.07)
      }

      StatCell {
        width: hudRow.cellWidth
        label: "GPU"
        value: root.ok ? root.gpuText() : "—"
        sub: root.ok ? root.gpuSub() : ""
        foreground: root.foreground
        valueColor: root.ok ? root.accent : root.foreground
        fontFamily: root.fontFamily
      }

      Rectangle {
        width: 1
        height: Style.space(24)
        anchors.verticalCenter: parent.verticalCenter
        color: root.alpha(root.foreground, 0.07)
      }

      StatCell {
        width: hudRow.cellWidth
        label: "VRAM"
        value: root.ok ? root.vramText() : "—"
        sub: root.ok ? root.vramSub() : ""
        foreground: root.foreground
        fontFamily: root.fontFamily
      }
    }
  }

  Column {
    id: compactLayout
    visible: root.compact
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(11)
    anchors.rightMargin: Style.space(11)
    spacing: Style.space(2)

    Item {
      width: parent.width
      implicitHeight: Math.max(compactDot.height, compactName.implicitHeight, compactValue.implicitHeight)

      Rectangle {
        id: compactDot
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(6)
        height: width
        radius: width / 2
        color: root.toneColor
        Behavior on color { ColorAnimation { duration: Style.duration(180) } }
      }

      Text {
        id: compactValue
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.decodeValue
        color: root.ok ? (root.decodeNow > 0 || root.prefillHero ? root.accent : root.dim) : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        textFormat: Text.PlainText
      }

      Text {
        id: compactName
        anchors.left: compactDot.right
        anchors.leftMargin: Style.space(7)
        anchors.right: compactValue.left
        anchors.rightMargin: Style.space(8)
        anchors.verticalCenter: parent.verticalCenter
        text: root.displayName + (root.laneName !== "" ? "  ·  " + root.laneName : "")
        color: root.ok ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Item {
      width: parent.width
      implicitHeight: Math.max(compactSubText.implicitHeight, compactRightText.implicitHeight)

      Text {
        id: compactSubText
        anchors.left: parent.left
        anchors.right: compactRightText.left
        anchors.rightMargin: Style.space(8)
        anchors.verticalCenter: parent.verticalCenter
        text: root.compactSub
        color: root.ok ? root.dim : root.urgent
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: compactRightText
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.compactRightSub
        color: root.ok ? (root.active ? root.accent : root.dim) : root.urgent
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: root.active
        textFormat: Text.PlainText
      }
    }
  }

  MouseArea {
    id: hover
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.NoButton
  }

  PanelToolTip {
    visible: hover.containsMouse && root.tipText !== ""
    fontFamily: root.fontFamily
    text: root.tipText
  }
}
