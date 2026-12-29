# Release notes

## 0.1.3

- Use RTK 1.4.0 on the Hermes host and in each backend that uses RTK. The supplied container layer installs it.
- RTK filters output from supported Terraform, Nix, Ansible and OpenTofu commands.
- If `git diff` fails, RTK keeps the original Git error text and exit code.
- RTK keeps Jest's positional `run` argument and falls back to native grep output when grep rejects options added by RTK.
- RTK reads Vitest 5 JSON reports and keeps a JSON report file that you request.
- The plugin leaves standalone `--help` and `-h` commands unchanged. Docker and remote backends still require explicit opt-in.

## 0.1.2

- This update supports RTK 1.2.1. Use it on the Hermes host and in each backend that uses RTK. The supplied container layer installs it.
- RTK now filters output from more Cargo commands, including commands that select a Rust toolchain.
- Plugin settings are unchanged. Docker and remote backends still require explicit opt-in.