"""Use the same Linux accessibility interface as a screen reader."""
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi


def walk(node):
    yield node
    for i in range(node.get_child_count()):
        child = node.get_child_at_index(i)
        if child is not None:
            yield from walk(child)


def find(name, role=None):
    for node in walk(Atspi.get_desktop(0)):
        if node.get_name() == name and (role is None or node.get_role() == role):
            return node


def wait(test):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        x = test()
        if x:
            return x
        time.sleep(0.05)
    nodes = list(walk(Atspi.get_desktop(0)))
    names = {"Approve once", "Deny", "End of files", "Run this command?"}
    found = [(node.get_name(), node.get_role_name()) for node in nodes if node.get_name() in names]
    raise AssertionError(f"Expected accessible control did not appear; nodes={len(nodes)}, controls={found}")


def approve():
    return find("Approve once", Atspi.Role.PUSH_BUTTON)


def enabled(node):
    return node.get_state_set().contains(Atspi.StateType.SENSITIVE)


assert Atspi.init() in (0, 1)
if sys.argv[1:] == ["--init"]:
    Atspi.get_desktop(0).get_child_count()
    sys.exit(0)
assert not enabled(wait(approve))
end = wait(lambda: find("End of files"))
assert end.scroll_to(Atspi.ScrollType.TOP_EDGE)
button = wait(lambda: node if (node := approve()) and enabled(node) else None)
actions = [button.get_action_name(i) for i in range(button.get_n_actions())]
action = next((i for i, name in enumerate(actions) if name in ("press", "click")), None)
assert action is not None, actions
assert button.do_action(action)
print("AT-SPI: scrolled to End of files and activated Approve once")
