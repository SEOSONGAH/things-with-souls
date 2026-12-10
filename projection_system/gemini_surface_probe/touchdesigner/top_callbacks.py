"""Embedded as the Script TOP's Callbacks DAT by bootstrap.py."""


def onSetupParameters(scriptOp):
    return


def onPulse(par):
    return


def onCook(scriptOp):
    scriptOp.parent().op('runtime').module.render(scriptOp)
    return
