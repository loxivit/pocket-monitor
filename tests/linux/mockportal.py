"""A stand-in for KDE's screen-sharing portal (RemoteDesktop + ScreenCast), for run_e2e.sh.
Writes every mouse/keyboard request to $INPUT_LOG."""
import asyncio, os, socket
KEEP=[]
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method, dbus_property, PropertyAccess
from dbus_next import Message, Variant, BusType
bus = None
def respond(handle, results):
    async def later():
        await asyncio.sleep(0.05)
        await bus.send(Message.new_signal(handle, 'org.freedesktop.portal.Request', 'Response', 'ua{sv}', [0, results]))
    asyncio.get_event_loop().create_task(later())
def hpath(sender, opts):
    return f"/org/freedesktop/portal/desktop/request/{sender[1:].replace('.','_')}/{opts['handle_token'].value}"
SENDER = {}
class SC(ServiceInterface):
    def __init__(self): super().__init__('org.freedesktop.portal.ScreenCast')
    @dbus_property(access=PropertyAccess.READ)
    def AvailableSourceTypes(self) -> 'u': return 7
    @dbus_property(access=PropertyAccess.READ)
    def AvailableCursorModes(self) -> 'u': return 7
    @dbus_property(access=PropertyAccess.READ)
    def version(self) -> 'u': return 5
    @method()
    def SelectSources(self, session: 'o', opts: 'a{sv}') -> 'o':
        print('mock: SelectSources types', opts['types'].value, 'cursor', opts['cursor_mode'].value)
        h = hpath(SENDER['s'], opts); respond(h, {}); return h
    @method()
    def OpenPipeWireRemote(self, session: 'o', opts: 'a{sv}') -> 'h':
        so = socket.socket(socket.AF_UNIX); so.connect(os.environ['XDG_RUNTIME_DIR'] + '/pipewire-0'); KEEP.append(so); return so.fileno()
class RD(ServiceInterface):
    def __init__(self): super().__init__('org.freedesktop.portal.RemoteDesktop')
    @dbus_property(access=PropertyAccess.READ)
    def AvailableDeviceTypes(self) -> 'u': return 3
    @dbus_property(access=PropertyAccess.READ)
    def version(self) -> 'u': return 2
    @method()
    def CreateSession(self, opts: 'a{sv}') -> 'o':
        h = hpath(SENDER['s'], opts)
        respond(h, {'session_handle': Variant('s', '/org/freedesktop/portal/desktop/session/x/' + opts['session_handle_token'].value)}); return h
    @method()
    def SelectDevices(self, session: 'o', opts: 'a{sv}') -> 'o':
        h = hpath(SENDER['s'], opts); respond(h, {}); return h
    @method()
    def Start(self, session: 'o', parent: 's', opts: 'a{sv}') -> 'o':
        h = hpath(SENDER['s'], opts)
        respond(h, {'restore_token': Variant('s', 'tok123'), 'devices': Variant('u', 3), 'streams': Variant('a(ua{sv})', [[int(os.environ['NODE']), {'mapping_id': Variant('s', 'Virtual-test'), 'size': Variant('(ii)', [1920, 1080]), 'source_type': Variant('u', 4)}]])})
        return h
    @method()
    def NotifyPointerMotionAbsolute(self, session: 'o', opts: 'a{sv}', stream: 'u', x: 'd', y: 'd'):
        open(os.environ['INPUT_LOG'],'a').write(f'move {x:.0f} {y:.0f}\n')
    @method()
    def NotifyPointerButton(self, session: 'o', opts: 'a{sv}', button: 'i', state: 'u'):
        open(os.environ['INPUT_LOG'],'a').write(f'button {button} {state}\n')
    @method()
    def NotifyPointerAxisDiscrete(self, session: 'o', opts: 'a{sv}', axis: 'u', steps: 'i'):
        open(os.environ['INPUT_LOG'],'a').write(f'scroll {axis} {steps}\n')
    @method()
    def NotifyKeyboardKeycode(self, session: 'o', opts: 'a{sv}', key: 'i', state: 'u'):
        open(os.environ['INPUT_LOG'],'a').write(f'key {key} {state}\n')
async def main():
    global bus
    bus = await MessageBus(bus_type=BusType.SESSION, negotiate_unix_fd=True).connect()
    bus.export('/org/freedesktop/portal/desktop', SC()); bus.export('/org/freedesktop/portal/desktop', RD())
    await bus.request_name('org.freedesktop.portal.Desktop')
    # learn the client's unique name from the first call: patch via message handler
    def h(m):
        if m.destination == 'org.freedesktop.portal.Desktop' and m.sender: SENDER['s'] = m.sender
    bus.add_message_handler(h)
    print('mock portal up', flush=True)
    await asyncio.sleep(60)
asyncio.run(main())
