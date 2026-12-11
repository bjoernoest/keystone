"""A tiny payment gateway used by the Foreman coding-agent demo."""


class ClientV2:
    def charge(self, invoice, idempotency_key):
        return f"v2:{invoice}:{idempotency_key}"


class ClientV3:
    def charge(self, invoice, idempotency_key):
        if "-" not in idempotency_key:
            raise ValueError("v3 requires a namespaced idempotency key")
        return f"v3:{invoice}:{idempotency_key}"


def current_client():
    return ClientV2()
