"""A stand-in for Plasma's system tray: registers the tray icon, prints its menu, clicks
a few items. Used by run_tray.sh."""
import asyncio, json, sys, time
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method
from dbus_next import Message, MessageType, Variant
REG = []
class W(ServiceInterface):
    def __init__(self): super().__init__('org.kde.StatusNotifierWatcher')
    @method()
    def RegisterStatusNotifierItem(self, s: 's'): REG.append(s)
async def call(bus, dest, path, iface, member, sig='', body=None):
    r = await bus.call(Message(destination=dest, path=path, interface=iface, member=member, signature=sig, body=body or []))
    if r.message_type == MessageType.ERROR: raise RuntimeError(r.body)
    return r.body
def flat(node, depth=0, out=None):
    out = [] if out is None else out
    i, props, kids = node
    p = {k: v.value for k, v in props.items()}
    out.append((i, depth, p))
    for k in kids: flat(k.value, depth + 1, out)
    return out
async def main():
    bus = await MessageBus().connect(); bus.export('/StatusNotifierWatcher', W()); await bus.request_name('org.kde.StatusNotifierWatcher')
    for _ in range(100):
        if REG: break
        await asyncio.sleep(0.1)
    print('registered:', REG)
    item = REG[0]
    await asyncio.sleep(1.5)  # let the server start
    get = lambda iface, prop: call(bus, item, '/StatusNotifierItem' if 'Status' in iface else '/MenuBar', 'org.freedesktop.DBus.Properties', 'Get', 'ss', [iface, prop])
    pm = (await get('org.kde.StatusNotifierItem', 'IconPixmap'))[0].value
    tip = (await get('org.kde.StatusNotifierItem', 'ToolTip'))[0].value
    print('icon sizes:', [(w, h, len(b)) for w, h, b in pm], '| tooltip:', tip[2], '/', tip[3])
    async def menu():
        rev, root = await call(bus, item, '/MenuBar', 'com.canonical.dbusmenu', 'GetLayout', 'iias', [0, -1, []])
        return flat(root)
    m = await menu()
    for i, d, p in m[1:]:
        if p.get('type') == 'separator': print('  ' * d + '----'); continue
        mark = {1: '[x] ', 0: '[ ] '}.get(p.get('toggle-state'), '') if 'toggle-type' in p else ''
        print('  ' * d + mark + p['label'] + ('' if p.get('enabled', True) else '  (info)'))
    def find(label): return next(i for i, d, p in (m) if p.get('label') == label)
    for label in ('60 fps', 'Start at login', 'Streaming'):
        await call(bus, item, '/MenuBar', 'com.canonical.dbusmenu', 'Event', 'isvu', [find(label), 'clicked', Variant('s', ''), 0])
        await asyncio.sleep(2.5); m = await menu()
        print('clicked', label, '->', [ (p['label'], p.get('toggle-state')) for i, d, p in m if p.get('label') in (label,)], '| status line:', m[1][2]['label'])
asyncio.run(main())
