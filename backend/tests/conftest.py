import os

# Never start the daily autopilot clock inside tests.
os.environ["STUDIO_AUTOPILOT_LOOP"] = "0"
# Tests run as a single all-in-one studio, whatever this machine's .env says (the laptop is a "maker").
os.environ["STUDIO_ROLE"] = "all"
os.environ["PUBLIC_URL"] = "http://127.0.0.1:3000"
