"""
A local asyncua server for tests that need a real OPC UA endpoint.

    async with local_opcua_server({"t0": 1.0, "flag": False}) as srv:
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint})
        ...
        await srv.write("t0", 2.0)

Variables are created as string node ids "GVL.<name>" in namespace "urn:test",
so their addresses are f"ns={srv.idx};s=GVL.<name>" (srv.address(name)).
"""

import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from asyncua import Server, ua


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class LocalOpcuaServer:
    server: Server
    endpoint: str
    idx: int
    nodes: dict[str, Any] = field(default_factory=dict)

    def address(self, name: str) -> str:
        return f"ns={self.idx};s=GVL.{name}"

    async def add(self, name: str, value: Any, variant_type: ua.VariantType | None = None) -> str:
        node = await self.server.nodes.objects.add_variable(
            ua.NodeId(f"GVL.{name}", self.idx), name, value, varianttype=variant_type
        )
        await node.set_writable()
        self.nodes[name] = node
        return self.address(name)

    async def write(self, name: str, value: Any) -> None:
        node = self.nodes[name]
        variant_type = await node.read_data_type_as_variant_type()
        await node.write_value(ua.Variant(value, variant_type))

    async def set_limit(self, attr: str, value: int) -> None:
        """Write a ServerCapabilities limit, e.g. set_limit("MaxMonitoredItems", 10)."""
        oid = getattr(ua.ObjectIds, f"Server_ServerCapabilities_{attr}", None)
        if oid is None:
            oid = getattr(ua.ObjectIds, f"Server_ServerCapabilities_OperationLimits_{attr}")
        await self.server.get_node(oid).write_value(ua.Variant(value, ua.VariantType.UInt32))

    def session_count(self) -> int:
        """Sessions the server currently holds (activated by a client)."""
        return len(self.server.iserver._external_sessions)

    def connection_count(self) -> int:
        """Open client TCP connections."""
        return len(self.server.bserver.clients) if self.server.bserver else 0

    def subscription_count(self) -> int:
        return len(self.server.iserver.subscription_service.subscriptions)


@asynccontextmanager
async def local_opcua_server(variables: dict[str, Any] | None = None, port: int | None = None):
    endpoint = f"opc.tcp://127.0.0.1:{port or free_port()}/test"
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    idx = await server.register_namespace("urn:test")
    srv = LocalOpcuaServer(server=server, endpoint=endpoint, idx=idx)
    for name, value in (variables or {}).items():
        await srv.add(name, value)
    async with server:
        yield srv
