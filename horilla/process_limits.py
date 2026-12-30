"""
What a script of ``limited_process.py`` calls to limit its own process. The script loads
this file by its path, so only the standard library may be used here.
"""


def limit_process(memory_mb, seconds):
    """Give up what the work does not need. A system may not offer all of it."""
    try:
        import resource
    except ImportError:  # Windows
        return
    for name, most in (
        ("RLIMIT_AS", memory_mb * 1024 * 1024),
        # The timer is exact; this holds even if it were stopped.
        ("RLIMIT_CPU", int(seconds) + 2),
        ("RLIMIT_CORE", 0),
        ("RLIMIT_FSIZE", 0),
        ("RLIMIT_NPROC", 0),
        ("RLIMIT_NOFILE", 0),
    ):
        try:
            kind = getattr(resource, name)
            _soft, hard = resource.getrlimit(kind)
            if hard != resource.RLIM_INFINITY:
                most = min(most, hard)
            resource.setrlimit(kind, (most, most))
        except (AttributeError, ValueError, OSError):
            continue


def start_timer(seconds):
    """The system ends this process after so many seconds, whatever it does."""
    import signal

    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.setitimer(signal.ITIMER_REAL, seconds)
