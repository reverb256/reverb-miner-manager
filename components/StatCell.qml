pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Dense HUD stat cell: small-caps overline label, bold value, optional dim
// sub-line. Callers set a fixed width so number columns stay put between polls.
Item {
  id: root

  property string label: ""
  property string value: "—"
  property string sub: ""
  property color foreground: Commons.Color.foreground
  property color valueColor: root.foreground
  property string fontFamily: Style.font.family
  property bool alignRight: false

  readonly property color dim: Qt.darker(foreground, 1.55)

  implicitWidth: column.implicitWidth
  implicitHeight: column.implicitHeight

  Column {
    id: column
    width: root.width > 0 ? root.width : implicitWidth
    spacing: Style.space(1)

    Text {
      width: parent.width
      horizontalAlignment: root.alignRight ? Text.AlignRight : Text.AlignLeft
      text: root.label.toUpperCase()
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: true
      font.letterSpacing: 1.2
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      width: parent.width
      horizontalAlignment: root.alignRight ? Text.AlignRight : Text.AlignLeft
      text: root.value
      color: root.valueColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: root.sub !== ""
      width: parent.width
      horizontalAlignment: root.alignRight ? Text.AlignRight : Text.AlignLeft
      text: root.sub
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }
  }
}
