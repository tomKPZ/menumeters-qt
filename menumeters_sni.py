"""StatusNotifierItem and com.canonical.dbusmenu exported with dbus-python.

QSystemTrayIcon reports QCoreApplication::applicationName() as every icon's
Id, so a tray cannot tell a process's icons apart (for example to order
them). Items here carry their own Id. They share one session-bus connection,
each at its own object path, and register again whenever a
StatusNotifierWatcher appears, so they survive tray restarts.

dbus-python dispatches on the GLib main loop, which Qt's event loop runs on
Linux.
"""

import array
import sys

import dbus
import dbus.mainloop.glib
import dbus.service

WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
ITEM_IFACE = "org.kde.StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
PROPS_IFACE = "org.freedesktop.DBus.Properties"

_bus = None


def session_bus():
    global _bus
    if _bus is None:
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        _bus = dbus.SessionBus()
    return _bus


def _pixmap_vector(image):
    """Convert a QImage to an SNI a(iiay) pixmap list (ARGB32, big endian)."""
    from PyQt6.QtGui import QImage

    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = image.width(), image.height()
    data = array.array("I", image.constBits().asstring(width * height * 4))
    if sys.byteorder == "little":
        data.byteswap()
    return dbus.Array(
        [
            dbus.Struct(
                (width, height, dbus.ByteArray(data.tobytes())),
                signature="iiay",
            )
        ],
        signature="(iiay)",
    )


def _props(obj, iface, name):
    props = obj._properties()
    if iface not in props:
        raise dbus.exceptions.DBusException(
            f"No such interface {iface}",
            name="org.freedesktop.DBus.Error.UnknownInterface",
        )
    if name is None:
        return dbus.Dictionary(props[iface], signature="sv")
    if name not in props[iface]:
        raise dbus.exceptions.DBusException(
            f"No such property {name}",
            name="org.freedesktop.DBus.Error.UnknownProperty",
        )
    return props[iface][name]


class Menu(dbus.service.Object):
    """A flat dbusmenu: disabled label rows, a separator, and actions."""

    ROOT = 0

    def __init__(self, bus, path, labels, actions):
        """labels: callable returning the info rows' text.
        actions: list of (label, callback) shown after the separator."""
        super().__init__(bus, path)
        self.labels = labels
        self.actions = actions
        self.revision = 1
        self.current = list(labels())

    def _ids(self):
        n = len(self.current)
        return (
            list(range(1, n + 1)),
            n + 1,
            list(range(n + 2, n + 2 + len(self.actions))),
        )

    def _all_ids(self):
        rows, separator, actions = self._ids()
        return [self.ROOT] + rows + [separator] + actions

    def _item_props(self, item_id):
        rows, separator, actions = self._ids()
        if item_id == self.ROOT:
            return {"children-display": dbus.String("submenu")}
        if item_id in rows:
            return {
                "label": dbus.String(self.current[item_id - 1]),
                "enabled": dbus.Boolean(False),
            }
        if item_id == separator:
            return {"type": dbus.String("separator")}
        if item_id in actions:
            return {
                "label": dbus.String(self.actions[actions.index(item_id)][0])
            }
        return None

    def _node(self, item_id, depth):
        props = dbus.Dictionary(self._item_props(item_id), signature="sv")
        children = dbus.Array([], signature="v")
        if item_id == self.ROOT and depth != 0:
            rows, separator, actions = self._ids()
            for child in rows + [separator] + actions:
                children.append(self._node(child, depth - 1))
        return dbus.Struct(
            (dbus.Int32(item_id), props, children), signature="ia{sv}av"
        )

    def refresh(self):
        """Re-read the info rows and tell clients about changed labels."""
        labels = list(self.labels())
        if len(labels) != len(self.current):
            self.current = labels
            self.revision += 1
            self.LayoutUpdated(self.revision, self.ROOT)
            return
        changed = [
            dbus.Struct(
                (
                    dbus.Int32(i + 1),
                    dbus.Dictionary(
                        {"label": dbus.String(new)}, signature="sv"
                    ),
                ),
                signature="ia{sv}",
            )
            for i, (old, new) in enumerate(zip(self.current, labels))
            if old != new
        ]
        self.current = labels
        if changed:
            self.ItemsPropertiesUpdated(
                dbus.Array(changed, signature="(ia{sv})"),
                dbus.Array([], signature="(ias)"),
            )

    def _properties(self):
        return {
            MENU_IFACE: {
                "Version": dbus.UInt32(3),
                "TextDirection": dbus.String("ltr"),
                "Status": dbus.String("normal"),
                "IconThemePath": dbus.Array([], signature="s"),
            }
        }

    @dbus.service.method(PROPS_IFACE, in_signature="ss", out_signature="v")
    def Get(self, iface, name):
        return _props(self, iface, name)

    @dbus.service.method(PROPS_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return _props(self, iface, None)

    @dbus.service.method(
        MENU_IFACE, in_signature="iias", out_signature="u(ia{sv}av)"
    )
    def GetLayout(self, parent_id, recursion_depth, property_names):
        if self._item_props(parent_id) is None:
            raise dbus.exceptions.DBusException(f"No such item {parent_id}")
        return dbus.UInt32(self.revision), self._node(
            parent_id, recursion_depth
        )

    @dbus.service.method(
        MENU_IFACE, in_signature="aias", out_signature="a(ia{sv})"
    )
    def GetGroupProperties(self, ids, property_names):
        if not ids:
            ids = self._all_ids()
        result = dbus.Array([], signature="(ia{sv})")
        for item_id in ids:
            props = self._item_props(item_id)
            if props is None:
                continue
            if property_names:
                props = {k: v for k, v in props.items() if k in property_names}
            result.append(
                dbus.Struct(
                    (
                        dbus.Int32(item_id),
                        dbus.Dictionary(props, signature="sv"),
                    ),
                    signature="ia{sv}",
                )
            )
        return result

    @dbus.service.method(MENU_IFACE, in_signature="is", out_signature="v")
    def GetProperty(self, item_id, name):
        props = self._item_props(item_id) or {}
        if name not in props:
            raise dbus.exceptions.DBusException(
                f"No property {name} on item {item_id}"
            )
        return props[name]

    def _event(self, item_id, event_id):
        _, _, actions = self._ids()
        if event_id == "clicked" and item_id in actions:
            self.actions[actions.index(item_id)][1]()
            return True
        return self._item_props(item_id) is not None

    @dbus.service.method(MENU_IFACE, in_signature="isvu", out_signature="")
    def Event(self, item_id, event_id, data, timestamp):
        self._event(item_id, event_id)

    @dbus.service.method(MENU_IFACE, in_signature="a(isvu)", out_signature="ai")
    def EventGroup(self, events):
        errors = [i for (i, e, _, _) in events if not self._event(i, e)]
        return dbus.Array(errors, signature="i")

    @dbus.service.method(MENU_IFACE, in_signature="i", out_signature="b")
    def AboutToShow(self, item_id):
        self.refresh()
        return False

    @dbus.service.method(MENU_IFACE, in_signature="ai", out_signature="aiai")
    def AboutToShowGroup(self, ids):
        self.refresh()
        return dbus.Array([], signature="i"), dbus.Array([], signature="i")

    @dbus.service.signal(MENU_IFACE, signature="a(ia{sv})a(ias)")
    def ItemsPropertiesUpdated(self, updated, removed):
        pass

    @dbus.service.signal(MENU_IFACE, signature="ui")
    def LayoutUpdated(self, revision, parent):
        pass

    @dbus.service.signal(MENU_IFACE, signature="iu")
    def ItemActivationRequested(self, item_id, timestamp):
        pass


class StatusNotifierItem(dbus.service.Object):
    """One tray icon with its own Id, at /StatusNotifierItem/<item_id>."""

    def __init__(self, item_id, title, tooltip, labels, actions):
        bus = session_bus()
        path = f"/StatusNotifierItem/{item_id.replace('-', '_')}"
        super().__init__(bus, path)
        self.path = path
        self.item_id = item_id
        self.title = title
        self.tooltip = tooltip
        self.pixmap = dbus.Array([], signature="(iiay)")
        self.menu = Menu(bus, path + "/Menu", labels, actions)
        self._watch = bus.watch_name_owner(WATCHER_NAME, self._watcher_changed)

    def _watcher_changed(self, owner):
        if not owner:
            return
        try:
            watcher = session_bus().get_object(WATCHER_NAME, WATCHER_PATH)
            watcher.RegisterStatusNotifierItem(
                self.path,
                dbus_interface=WATCHER_NAME,
                reply_handler=lambda: None,
                error_handler=lambda e: print(
                    f"{self.item_id}: tray registration failed: {e}",
                    file=sys.stderr,
                ),
            )
        except dbus.exceptions.DBusException as e:
            print(
                f"{self.item_id}: tray registration failed: {e}",
                file=sys.stderr,
            )

    def set_image(self, image):
        """Show a QImage as the icon."""
        self.pixmap = _pixmap_vector(image)
        self.NewIcon()

    def refresh_menu(self):
        self.menu.refresh()

    def _properties(self):
        empty_pixmap = dbus.Array([], signature="(iiay)")
        tooltip = dbus.Struct(
            ("", empty_pixmap, self.tooltip, ""), signature="sa(iiay)ss"
        )
        return {
            ITEM_IFACE: {
                "Category": dbus.String("Hardware"),
                "Id": dbus.String(self.item_id),
                "Title": dbus.String(self.title),
                "Status": dbus.String("Active"),
                "WindowId": dbus.Int32(0),
                "IconThemePath": dbus.String(""),
                "IconName": dbus.String(""),
                "IconPixmap": self.pixmap,
                "OverlayIconName": dbus.String(""),
                "OverlayIconPixmap": empty_pixmap,
                "AttentionIconName": dbus.String(""),
                "AttentionIconPixmap": empty_pixmap,
                "AttentionMovieName": dbus.String(""),
                "ToolTip": tooltip,
                "ItemIsMenu": dbus.Boolean(False),
                "Menu": dbus.ObjectPath(self.menu.__dbus_object_path__),
            }
        }

    @dbus.service.method(PROPS_IFACE, in_signature="ss", out_signature="v")
    def Get(self, iface, name):
        return _props(self, iface, name)

    @dbus.service.method(PROPS_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return _props(self, iface, None)

    @dbus.service.method(ITEM_IFACE, in_signature="ii", out_signature="")
    def ContextMenu(self, x, y):
        pass

    @dbus.service.method(ITEM_IFACE, in_signature="ii", out_signature="")
    def Activate(self, x, y):
        pass

    @dbus.service.method(ITEM_IFACE, in_signature="ii", out_signature="")
    def SecondaryActivate(self, x, y):
        pass

    @dbus.service.method(ITEM_IFACE, in_signature="is", out_signature="")
    def Scroll(self, delta, orientation):
        pass

    @dbus.service.signal(ITEM_IFACE, signature="")
    def NewIcon(self):
        pass

    @dbus.service.signal(ITEM_IFACE, signature="")
    def NewTitle(self):
        pass

    @dbus.service.signal(ITEM_IFACE, signature="")
    def NewToolTip(self):
        pass

    @dbus.service.signal(ITEM_IFACE, signature="s")
    def NewStatus(self, status):
        pass
