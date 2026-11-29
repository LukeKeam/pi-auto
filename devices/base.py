"""The plugin contract for pi-auto devices.

A device plugin answers three questions, all cheap and passive:

  * detect()        — is this device present on THIS machine? (bool)
  * read()          — what do we know about it without touching the bus?
                      (dict, may be empty)
  * capabilities()  — what can it do? e.g. ['gnss', 'cellular']

The collector stays the sole owner of every serial port: plugins report,
they never read a device live. Copy ``template.py`` to add your own.
"""


class DevicePlugin(object):

    name = 'base'

    def __init__(self, hat_cfg=None):
        self.cfg = hat_cfg or {}

    def detect(self):
        raise NotImplementedError

    def read(self):
        return {}

    def capabilities(self):
        return []
