// Pure number formatting helpers — no QML dependency.
// Importable from any QML file via "import 'util/format.js' as Format".

function scaleNumber(value, units) {
  var rate = Number(value)
  if (!isFinite(rate) || rate <= 0) return "—"
  var tier = 0
  while (rate >= 1000 && tier < units.length - 1) {
    rate /= 1000
    tier++
  }
  return rate.toFixed(rate < 10 ? 2 : (rate < 100 ? 1 : 0)) + " " + units[tier]
}

function formatHashrate(value) {
  return scaleNumber(value, ["H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s"])
}

function formatPower(value) {
  var watts = Number(value)
  if (!isFinite(watts) || watts <= 0) return "—"
  return watts.toFixed(0) + "W"
}

function formatAgo(timestamp) {
  if (!timestamp) return "never"
  var seconds = (Date.now() - timestamp) / 1000
  if (seconds < 15) return "just now"
  if (seconds < 90) return Math.round(seconds) + "s ago"
  if (seconds < 3600) return Math.round(seconds / 60) + "m ago"
  return Math.round(seconds / 3600) + "h ago"
}

function formatTemp(value) {
  var temp = Number(value)
  if (!isFinite(temp) || temp <= 0) return "—"
  return temp.toFixed(0) + "°C"
}

function formatFan(value) {
  var fan = Number(value)
  if (!isFinite(fan) || fan <= 0) return "—"
  return fan.toFixed(0) + "%"
}

function formatPercent(value) {
  var pct = Number(value)
  if (!isFinite(pct)) return "—"
  return pct.toFixed(1) + "%"
}

// Money, with the symbol the currency actually uses. Unknown codes fall back
// to a plain "CODE " prefix rather than guessing a symbol.
function formatFiat(value, currency) {
  var amount = Number(value)
  if (!isFinite(amount)) return "—"
  var symbols = { USD: "$", CAD: "CA$", EUR: "€", GBP: "£" }
  var code = String(currency || "USD").toUpperCase()
  var prefix = symbols[code] || code + " "
  var abs = Math.abs(amount)
  var digits = abs >= 1000 ? 0 : (abs >= 100 ? 1 : 2)
  var text = abs.toFixed(digits)
  var dot = text.indexOf(".")
  var whole = (dot >= 0 ? text.slice(0, dot) : text).replace(/\B(?=(\d{3})+(?!\d))/g, ",")
  var rest = dot >= 0 ? text.slice(dot) : ""
  return (amount < 0 ? "-" : "") + prefix + whole + rest
}

// Coin amounts: keep enough precision to be useful at sub-coin daily rates.
function formatCoins(value) {
  var amount = Number(value)
  if (!isFinite(amount)) return "—"
  if (amount >= 100) return amount.toFixed(1)
  if (amount >= 1) return amount.toFixed(2)
  return amount.toFixed(4)
}

// Storage sizes for VRAM and model files (KiB/MiB/GiB) — decimal-ish
// binary units, matching what `du`-style tools print.
function formatStorage(bytes) {
  var value = Number(bytes)
  if (!isFinite(value) || value <= 0) return "—"
  var units = ["B", "KB", "MB", "GB", "TB"]
  var tier = 0
  while (value >= 1024 && tier < units.length - 1) {
    value /= 1024
    tier++
  }
  return value.toFixed(value < 10 ? 1 : 0) + " " + units[tier]
}

function formatMiB(mib) {
  return formatStorage(Number(mib) * 1048576)
}

// Generation/prefill token rate in tok/s. Keeps two significant decimals
// below 10 so slow lanes do not collapse to a flat "0".
function formatRate(value) {
  var rate = Number(value)
  if (!isFinite(rate) || rate < 0) return "—"
  if (rate === 0) return "0"
  if (rate >= 1000) return (rate / 1000).toFixed(2) + "k"
  if (rate >= 100) return rate.toFixed(0)
  if (rate >= 10) return rate.toFixed(1)
  if (rate >= 1) return rate.toFixed(1)
  return rate.toFixed(2)
}

// Compact duration for live HUD cells: ms, s, m, h.
function formatSeconds(value) {
  var seconds = Number(value)
  if (!isFinite(seconds) || seconds < 0) return "—"
  if (seconds === 0) return "0s"
  if (seconds < 1) return Math.round(seconds * 1000) + "ms"
  if (seconds < 120) return Math.round(seconds) + "s"
  if (seconds < 3600) {
    var minutes = seconds / 60
    return (minutes < 10 ? minutes.toFixed(1) : Math.round(minutes)) + "m"
  }
  return (seconds / 3600).toFixed(1) + "h"
}

// Token counters in the HUD footer: 163k, 2.51M, 1.20B.
function formatTokens(value) {
  var count = Number(value)
  if (!isFinite(count) || count <= 0) return "0"
  if (count >= 1e9) return (count / 1e9).toFixed(2) + "B"
  if (count >= 1e6) return (count / 1e6).toFixed(2) + "M"
  if (count >= 1e3) return (count / 1e3).toFixed(count < 1e4 ? 1 : 0) + "k"
  return String(Math.round(count))
}
