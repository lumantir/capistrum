import threading

from capistrum.approve import DenyApprover, TTYApprover
from capistrum.engine import Decision


class Out:
    def __init__(self):
        self.text = ""

    def write(self, s):
        self.text += s

    def flush(self):
        pass

    def close(self):
        pass


class In:
    def __init__(self, answer=None):
        self.answer = answer
        self.never = threading.Event()

    def readline(self):
        if self.answer is None:
            self.never.wait(5)
            return ""
        return self.answer

    def close(self):
        pass


def decision():
    return Decision("confirm", "send_email", {"to": "ana@acme.example"}, ["this action cannot be undone"],
                    effect="send", irreversible=True)


def ask(answer, timeout=2.0):
    out = Out()
    ok, how = TTYApprover(timeout=timeout, opener=lambda: (In(answer), out)).ask("c1", decision())
    return ok, how, out.text


def test_tty_yes():
    ok, _, text = ask("y\n")
    assert ok and "send_email" in text and "nothing has happened yet" in text


def test_tty_no_and_anything_else():
    assert ask("n\n")[0] is False
    assert ask("\n")[0] is False
    assert ask("ok\n")[0] is False


def test_tty_timeout_is_no():
    ok, how, _ = ask(None, timeout=0.2)
    assert ok is False


def test_tty_unavailable_is_no():
    def broken():
        raise OSError("no console")
    ok, how = TTYApprover(opener=broken).ask("c1", decision())
    assert ok is False and "no terminal" in how


def test_deny_approver():
    assert DenyApprover().ask("c1", decision())[0] is False
