pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../util/format.js" as Format

// One gateway client ("session") as a dense HUD row: name + live token rate on
// the first line, TTFT percentiles, request count and tokens out on the second.
Item {
  id: root

  required property var session
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property var data: session || ({})
  readonly property real rate: {
    if (data.tokS !== null && data.tokS !== undefined) return Number(data.tokS)
    if (data.tokS5m !== null && data.tokS5m !== undefined) return Number(data.tokS5m)
    return -1
  }
  readonly property string rateText: root.rate >= 0
    ? Format.formatRate(root.rate) + " tok/s"
    : "— tok/s"
  readonly property bool hasNowRate: data.tokS !== null && data.tokS !== undefined
  readonly property string smoothText: (root.hasNowRate
      && data.tokS5m !== null && data.tokS5m !== undefined)
    ? "5m " + Format.formatRate(Number(data.tokS5m))
    : ""
  readonly property string ttftText: {
    if (Number(data.ttftCount || 0) <= 0
        || data.ttftP50Seconds === null || data.ttftP50Seconds === undefined)
      return "TTFT —"
    var suffix = data.ttftRolling === true && Number(data.ttftWindowSeconds || 0) > 0
      ? " · " + Math.round(Number(data.ttftWindowSeconds)) + "s"
      : " · life"
    return "TTFT " + Format.formatSeconds(Number(data.ttftP50Seconds))
      + " / " + Format.formatSeconds(Number(data.ttftP95Seconds)) + suffix
  }
  readonly property string modelsText: Array.isArray(data.models) && data.models.length > 0
    ? data.models.slice(0, 2).join(" · ")
    : ""
  readonly property string detailText: {
    var parts = [root.ttftText]
    parts.push(Number(data.requests || 0) + " req")
    if (Number(data.errors || 0) > 0) parts.push(Number(data.errors) + " err")
    if (root.modelsText !== "") parts.push(root.modelsText)
    return parts.join("  ·  ")
  }

  implicitHeight: surface.implicitHeight

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  BorderSurface {
    id: surface
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    color: root.alpha(root.foreground, root.rate > 0 ? 0.045 : 0.022)
    borderSpec: Number(root.data.errors || 0) > 0
      ? Border.flat(root.alpha(root.urgent, 0.25), 1)
      : Border.none()
    implicitHeight: layout.implicitHeight + Style.spacing.md * 2
  }

  Column {
    id: layout
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    spacing: Style.space(2)

    Item {
      width: parent.width
      implicitHeight: Math.max(nameText.implicitHeight, rateText.implicitHeight)

      Text {
        id: nameText
        anchors.left: parent.left
        anchors.right: rateText.left
        anchors.rightMargin: Style.spacing.md
        anchors.verticalCenter: parent.verticalCenter
        text: String(root.data.client || "unknown")
        color: root.data.errors && Number(root.data.errors) > 0 ? root.urgent : root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: rateText
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.smoothText !== ""
          ? root.rateText + "  ·  " + root.smoothText
          : root.rateText
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        textFormat: Text.PlainText
      }
    }

    Item {
      width: parent.width
      implicitHeight: detail.implicitHeight

      Text {
        id: detail
        anchors.left: parent.left
        anchors.right: total.left
        anchors.rightMargin: Style.spacing.md
        anchors.verticalCenter: parent.verticalCenter
        text: root.detailText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: total
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: Format.formatTokens(Number(root.data.tokensOut || 0)) + " out"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        textFormat: Text.PlainText
      }
    }
  }
}
