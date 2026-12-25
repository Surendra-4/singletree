"""Pick the configuration file for an environment and print the settings it holds."""

import sys

CONFIG_DIR = "config"
CONFIG_BY_ENV = {
    "production": "app.prod.yaml",
    "staging": "app.staging.yaml",
}


def load(env):
    settings = {}
    with open(f"{CONFIG_DIR}/{CONFIG_BY_ENV[env]}") as handle:
        for line in handle:
            line = line.split("#")[0].strip()
            if line:
                key, value = line.split(":", 1)
                settings[key.strip()] = value.strip()
    return settings


if __name__ == "__main__":
    for key, value in sorted(load(sys.argv[1]).items()):
        print(f"{key} = {value}")
