pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Host power strip: CPU package power and each GPU's reported draw on one
// compact line, with their total. Entries come from live readings (RAPL for
// the CPU, nvidia-smi for the GPUs), so a mode change or a different card
// count appears without a code change.
Item {
  id: root

  property string title: ""
  property var entries: []
  property color foreground: Commons.Color.foreground
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)

  visible: title !== "" && entries.length > 0
  implicitHeight: surface.implicitHeight

  BorderSurface {
    id: surface
    anchors.fill: parent
    radius: Style.cornerRadius
    color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.025)
    borderSpec: Border.none()
    implicitHeight: flow.implicitHeight + Style.spacing.md * 2
  }

  Flow {
    id: flow
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    spacing: Style.spacing.md

    Text {
      text: root.title
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: true
      font.letterSpacing: 1.2
      textFormat: Text.PlainText
    }

    Repeater {
      model: root.entries

      Row {
        required property var modelData

        spacing: Style.space(4)

        Text {
          text: String(modelData.label || "")
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          textFormat: Text.PlainText
        }

        Text {
          text: String(modelData.value || "—")
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          textFormat: Text.PlainText
        }
      }
    }
  }
}
