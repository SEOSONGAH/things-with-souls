"""Embedded as the UDP In DAT's Callbacks DAT by bootstrap.py."""


def onReceive(dat, rowIndex, message, bytes, peer):
    # The ASCII 'message' representation does not preserve UTF-8 labels.
    dat.parent().op('runtime').module.receive(bytes, peer)
    return
