# SPDX-License-Identifier: GPL-3.0-or-later
"""Single source of truth for pi-auto's version and wire protocol version.

`__version__` is the agent release (shown by `pi-auto --version`, in the
local API /status, and in the User-Agent). `PROTOCOL_VERSION` is the wire
contract version sent as `X-FP-Protocol`; it changes only when the payload
shape breaks, never for agent releases. See docs/api-contract.md.
"""

__version__ = '0.1.0'
PROTOCOL_VERSION = '1'
