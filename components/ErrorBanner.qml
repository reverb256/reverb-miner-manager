pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// A banner surface for poller/action failures: the same alert card recipe as
// the desktop card (urgent tint, urgent border, dot plus caption).
BorderSurface {
  id: root

  property string message: ""
  property color urgent: Commons.Color.urgent
  property color foreground: Commons.Color.foreground
  property string fontFamily: Style.font.family

  color: Qt.rgba(root.urgent.r, root.urgent.g, root.urgent.b, 0.08)
  borderSpec: Border.flat(Qt.rgba(root.urgent.r, root.urgent.g, root.urgent.b, 0.25), 1)
  radius: Style.cornerRadius + Style.space(4)

  // The banner grows with its message. A fixed height made a long SSH error
  // wrap behind the next section instead of pushing it down — the same
  // overlap class as a control painted over a meter.
  implicitHeight: messageText.implicitHeight + Style.spacing.lg * 2

  Rectangle {
    id: errorDot
    anchors.left: parent.left
    anchors.leftMargin: Style.space(12)
    anchors.verticalCenter: parent.verticalCenter
    width: Style.space(5)
    height: width
    radius: width / 2
    color: root.urgent
  }

  Text {
    id: messageText
    anchors.left: errorDot.right
    anchors.right: parent.right
    anchors.leftMargin: Style.space(7)
    anchors.rightMargin: Style.space(12)
    anchors.verticalCenter: parent.verticalCenter
    text: root.message
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
    wrapMode: Text.WordWrap
    textFormat: Text.PlainText
  }
}
