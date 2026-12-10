"""Force rendering each frame, including timeout-to-black without new UDP."""


def onStart():
    me.parent().op('runtime').module.reset()
    return


def onFrameStart(frame):
    me.parent().op('effect').cook(force=True)
    return


def onFrameEnd(frame):
    return
