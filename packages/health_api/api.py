import logging
import socket
import struct
import uuid
from typing import Optional, Union

from flask import Flask, Blueprint, abort, jsonify, request
from flask_cors import CORS

from battery_drivers import Battery
from dt_triggers_utils import set_trigger
from health_api.boards import get_board
from health_api.constants import DEBUG
from health_api.knowledge_base import KnowledgeBase
from health_api.resources import all_resources, cached_resource

__all__ = [
    'HealthAPI'
]

__battery__: Union[None, Battery] = None


class HealthAPI(Flask):

    def __init__(self, app):
        global __battery__
        super(HealthAPI, self).__init__(__name__)
        self.url_map.strict_slashes = False
        # keep a link to the Battery object
        __battery__ = app.battery
        # create token for privileged operations
        KnowledgeBase.set('trigger/shutdown', str(uuid.uuid4()), ttl=-1)
        KnowledgeBase.set('trigger/reboot', str(uuid.uuid4()), ttl=-1)
        # register blueprints
        self.register_blueprint(api)
        # apply CORS settings
        CORS(self)
        # configure logging
        logging.getLogger('werkzeug').setLevel(logging.DEBUG if DEBUG else logging.WARNING)


api = Blueprint('api', __name__)


@api.route('/')
def _all():
    res = {}
    for resource in all_resources:
        value = cached_resource(resource)
        res.update(value)
    return jsonify(res)


@api.route('/trigger/<string:trigger>')
def _trigger(trigger: str):
    if not KnowledgeBase.has(f'trigger/{trigger}'):
        return jsonify({'status': 'error', 'message': f"Trigger '{trigger}' not supported"})
    # check token or provide one if wrong/none was given
    right_token = KnowledgeBase.get(f'trigger/{trigger}')
    given_token = request.args.get('token', default=None)
    if given_token != right_token:
        return jsonify({'status': 'needs-confirmation', 'token': right_token})
    value = request.args.get('value', default='health-api')
    # special case: trigger == shutdown
    if trigger == 'shutdown' and __battery__ is not None:
        # shutdown the battery first, then the host
        timeout = request.args.get('timeout', default=10)
        __battery__.turn_off(timeout, callback=lambda _: set_trigger(trigger, value))
    else:
        # set trigger
        try:
            set_trigger(trigger, value)
        except FileNotFoundError as e:
            return jsonify({'status': 'error', 'message': str(e)})
    # ---
    return jsonify({'status': 'ok'})


def _detect_wifi_interface() -> str:
    """Return the name of the WiFi interface.

    Predictable names first (``wlx*`` for USB dongles, ``wlp*`` or ``wlP*`` for PCI adapters, as on
    the Jetson Orin Nano), then the legacy ``wlan*`` names, then anything else the kernel calls
    ``wl*``. ``wlan0`` is only the answer when there is no WiFi interface at all.
    """
    interfaces = sorted(name for _, name in socket.if_nameindex())
    for prefix in ("wlx", "wlp", "wlP", "wlan", "wl"):
        for interface in interfaces:
            if interface.startswith(prefix):
                return interface
    return "wlan0"


def _get_ipv4_address(interface: str) -> Optional[str]:
    """Return the IPv4 address of a network interface, or None when it has none."""
    import fcntl
    siocgifaddr = 0x8915
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            ifreq = struct.pack("256s", interface[:15].encode("utf-8"))
            response = fcntl.ioctl(sock.fileno(), siocgifaddr, ifreq)
        except OSError:
            return None
    return socket.inet_ntoa(response[20:24])


@api.route('/network/wifi')
def _network_wifi():
    """Name and IPv4 address of the WiFi interface (used by the dashboard's hardware test)."""
    interface = _detect_wifi_interface()
    exists = interface in [name for _, name in socket.if_nameindex()]
    return jsonify({
        'interface': interface,
        'exists': exists,
        'ipv4': _get_ipv4_address(interface) if exists else None,
    })


@api.route('/battery/history')
def _battery_history():
    return jsonify({'history': __battery__.history() if __battery__ else []})


@api.route('/battery/info')
def _battery_info():
    info = __battery__.info if __battery__ is not None else get_board().get_battery_info()
    return jsonify(info)


@api.route('/<string:resource>')
def _partial(resource: str):
    try:
        return jsonify(cached_resource(resource))
    except KeyError:
        abort(404)
    except BaseException as e:
        return str(e)
