import os

# Never start the daily autopilot clock inside tests.
os.environ["STUDIO_AUTOPILOT_LOOP"] = "0"
