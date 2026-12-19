import sys


def _main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "qec":
        from .qec.cli import main as qec_main
        return qec_main(args[1:])
    from .pipeline import main
    return main(args)


if __name__ == "__main__":
    sys.exit(_main())
