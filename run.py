from apex import create_app
from config import Config

app = create_app()

if __name__ == "__main__":
    # Bound to localhost only: the desktop-replay launcher must never be network-exposed.
    app.run(host="127.0.0.1", port=Config.PORT, debug=False, threaded=True)
