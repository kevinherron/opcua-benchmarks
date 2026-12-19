"""o6 benchmark server with a synchronous Python getter for each scalar node."""

from o6_server import main

if __name__ == "__main__":
    raise SystemExit(main(python_read_callback=True))
