import sys
from . import pipeline, analytics

COMMANDS = {'tick': pipeline.tick, 'ideation': pipeline.ideation, 'daily': analytics.run_daily}

if __name__ == '__main__':
    COMMANDS[sys.argv[1]]()
