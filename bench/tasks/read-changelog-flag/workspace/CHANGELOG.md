# Changelog

All notable changes to `shipit` are listed here, newest first.

## 2.9.0 - 2026-02-17

### Added
- `status` shows the age of the last successful deploy.

### Fixed
- `deploy --dry-run` exited with code 1 when the plan was empty. It now exits with 0.
- The progress bar no longer flickers in narrow terminals.

## 2.8.0 - 2026-01-06

### Added
- `--timeout` sets how long `deploy` waits for a health check.

### Changed
- Health checks are retried three times before a deploy is marked as failed.

## 2.7.0 - 2025-11-24

### Changed
- The output of `--dry-run` lists the files in the order they would be uploaded.
- `shipit` needs Python 3.10 or newer.

### Fixed
- `rollback` failed when the release directory held a broken symlink.

## 2.6.0 - 2025-10-13

### Added
- `rollback` accepts `--dry-run` as well, and prints the release it would restore.
- `--json` prints the result of `status` as JSON.

### Fixed
- A crash when the config file had a trailing comma.

## 2.5.0 - 2025-09-01

### Added
- `init` writes a starter config file.

### Fixed
- `--dry-run` created the remote lock file even though nothing was deployed.
- Uploads of files larger than 2 GB were cut short.

## 2.4.0 - 2025-07-21

### Added
- `deploy` has a new `--dry-run` flag. It prints the plan and changes nothing on the server.
- `--verbose` can be given twice for debug output.

### Changed
- The planner skips files whose checksum already matches the server.

## 2.3.0 - 2025-06-09

### Added
- `--exclude` takes a glob pattern and can be repeated.

### Fixed
- Wrong exit code when the SSH connection dropped in the middle of an upload.

## 2.2.0 - 2025-04-28

### Changed
- Internal: `deploy` is split into a planning step and an apply step. This is groundwork for a
  dry-run mode in a later release. Nothing changes for users yet.
- Uploads run over four connections instead of one.

### Fixed
- `status` printed times in UTC although the config asked for local time.

## 2.1.0 - 2025-03-17

### Added
- `rollback` restores the release before the current one.
- `--config` reads the config file from another path.

### Fixed
- File modes were lost on upload.

## 2.0.0 - 2025-02-03

### Changed
- The config file is TOML. The old INI format is no longer read.
- `push` is renamed to `deploy`.

### Removed
- The `--force` flag. Use `exclude` rules in the config file instead.
