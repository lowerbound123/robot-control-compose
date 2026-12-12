"""Engine process. Run via scripts/prepare_simulation.py or with the serve subcommand."""

import adapter
from rc_sim.entry import main


if __name__ == "__main__":
    main(__file__, adapter)
