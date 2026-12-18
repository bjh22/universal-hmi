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
from asyncua.common import utils as server_utils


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
    # Monitored-item limits enforced by limit_monitored_items() (None = no limit)
    items_per_call: int | None = None
    items_per_subscription: int | None = None
    items_total: int | None = None
    # Read requests, as the node ids each asked for, recorded by count_reads()
    reads: list[list[str]] = field(default_factory=list)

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

    def monitored_item_counts(self) -> list[int]:
        """Monitored items on each subscription."""
        return [len(s.monitored_item_srv._monitored_items)
                for s in self.server.iserver.subscription_service.subscriptions.values()]

    def limit_subscriptions(self, count: int) -> None:
        """CreateSubscription answers BadTooManySubscriptions past this many."""
        self.server.iserver.max_subscriptions = count

    def limit_monitored_items(self, per_call: int | None = None,
                              per_subscription: int | None = None,
                              total: int | None = None) -> None:
        """Make CreateMonitoredItems refuse what a limited server would: a call with
        more than per_call items fails with BadTooManyOperations, and items past
        per_subscription or total get BadTooManyMonitoredItems. The asyncua server
        has no such limits of its own."""
        self.items_per_call = per_call
        self.items_per_subscription = per_subscription
        self.items_total = total
        service = self.server.iserver.subscription_service
        if getattr(service, "_limited", False):
            return
        original = service.create_monitored_items

        async def create_monitored_items(params, read_denial=None):
            if self.items_per_call is not None and len(params.ItemsToCreate) > self.items_per_call:
                raise server_utils.ServiceError(ua.StatusCodes.BadTooManyOperations)
            sub = service.subscriptions.get(params.SubscriptionId)
            on_sub = len(sub.monitored_item_srv._monitored_items) if sub else 0
            total = sum(self.monitored_item_counts())
            allowed = len(params.ItemsToCreate)
            if self.items_per_subscription is not None:
                allowed = min(allowed, max(0, self.items_per_subscription - on_sub))
            if self.items_total is not None:
                allowed = min(allowed, max(0, self.items_total - total))
            keep = list(params.ItemsToCreate[:allowed])
            refused = len(params.ItemsToCreate) - allowed
            params.ItemsToCreate = keep
            results = await original(params, read_denial) if keep else []
            for _ in range(refused):
                r = ua.MonitoredItemCreateResult()
                r.StatusCode = ua.StatusCode(ua.StatusCodes.BadTooManyMonitoredItems)
                results.append(r)
            return results

        service.create_monitored_items = create_monitored_items
        service._limited = True

    def tag_reads(self) -> list[list[str]]:
        """Recorded Read requests for this server's variables (leaving out the client's
        once-a-second checks of the server status, i=2256 and i=2259)."""
        return [r for r in self.reads if any(f"ns={self.idx};" in n for n in r)]

    def count_reads(self) -> None:
        """Record every Read request from now on in self.reads."""
        service = self.server.iserver.attribute_service
        if getattr(service, "_counted", False):
            return
        original = service.read

        def read(params, *args, **kwargs):
            self.reads.append([rv.NodeId.to_string() for rv in params.NodesToRead])
            return original(params, *args, **kwargs)

        service.read = read
        service._counted = True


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
