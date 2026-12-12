"""Sign or verify a canonical JSON statement with an explicitly trusted key."""

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .receipt_log import encode


def signed(private, body):
    return {"body": body, "signature": private.sign(encode(body).encode("utf-8")).hex()}


def verifier(hex_key):
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(hex_key))

    def authenticate(token):
        if not isinstance(token, dict) or set(token) != {"body", "signature"} or not isinstance(token["body"], dict):
            return None
        try:
            public.verify(bytes.fromhex(token["signature"]), encode(token["body"]).encode("utf-8"))
        except (InvalidSignature, ValueError, TypeError):
            return None
        return token["body"]

    return authenticate
