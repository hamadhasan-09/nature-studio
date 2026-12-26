"""Per-user Windows DPAPI protection for OAuth tokens stored in SQLite/PostgreSQL."""
from __future__ import annotations

import base64
import ctypes
import os
from ctypes import POINTER, Structure, byref, c_ubyte, c_uint32, c_void_p, c_wchar_p


class _DataBlob(Structure):
    _fields_ = [("cbData", c_uint32), ("pbData", POINTER(c_ubyte))]


class TokenVault:
    """Encrypt/decrypt tokens for the current Windows user; fail closed elsewhere."""

    description = "Nature Studio social OAuth token"
    ui_forbidden = 0x01

    @classmethod
    def seal(cls, value: str) -> str:
        if os.name != "nt":
            raise RuntimeError("Secure OAuth token storage is unavailable on this operating system.")
        raw = value.encode("utf-8")
        input_buffer = (c_ubyte * len(raw)).from_buffer_copy(raw)
        input_blob = _DataBlob(len(raw), ctypes.cast(input_buffer, POINTER(c_ubyte)))
        output_blob = _DataBlob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        protect = crypt32.CryptProtectData
        protect.argtypes = [POINTER(_DataBlob), c_wchar_p, POINTER(_DataBlob), c_void_p,
                            c_void_p, c_uint32, POINTER(_DataBlob)]
        protect.restype = ctypes.c_int
        if not protect(byref(input_blob), cls.description, None, None, None, cls.ui_forbidden, byref(output_blob)):
            raise OSError(ctypes.get_last_error(), "Windows could not protect the OAuth token.")
        try:
            encrypted = ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            kernel32.LocalFree.argtypes = [c_void_p]
            kernel32.LocalFree.restype = c_void_p
            kernel32.LocalFree(ctypes.cast(output_blob.pbData, c_void_p))
        return "dpapi:" + base64.urlsafe_b64encode(encrypted).decode("ascii")

    @classmethod
    def open(cls, sealed: str) -> str:
        if os.name != "nt":
            raise RuntimeError("Secure OAuth token storage is unavailable on this operating system.")
        if not sealed.startswith("dpapi:"):
            raise ValueError("The saved OAuth token has an unknown protection format.")
        encrypted = base64.urlsafe_b64decode(sealed[6:].encode("ascii"))
        input_buffer = (c_ubyte * len(encrypted)).from_buffer_copy(encrypted)
        input_blob = _DataBlob(len(encrypted), ctypes.cast(input_buffer, POINTER(c_ubyte)))
        output_blob = _DataBlob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        unprotect = crypt32.CryptUnprotectData
        unprotect.argtypes = [POINTER(_DataBlob), POINTER(c_wchar_p), POINTER(_DataBlob),
                              c_void_p, c_void_p, c_uint32, POINTER(_DataBlob)]
        unprotect.restype = ctypes.c_int
        if not unprotect(byref(input_blob), None, None, None, None, cls.ui_forbidden, byref(output_blob)):
            raise OSError(ctypes.get_last_error(), "Windows could not restore the OAuth token.")
        try:
            raw = ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            kernel32.LocalFree.argtypes = [c_void_p]
            kernel32.LocalFree.restype = c_void_p
            kernel32.LocalFree(ctypes.cast(output_blob.pbData, c_void_p))
        return raw.decode("utf-8")
