<p align="center"><img src="docs/images/banner.png" alt="QABATIX Slicer Agent — Slicing API for OrcaSlicer" width="100%"></p>

# QABATIX Slicer Agent for OrcaSlicer

[Русский](README.md) · **English**

A small self-hosted HTTP service that slices 3D models with [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer). Send a 3MF or STL file and choose the printer, print profile and filaments. The agent returns:

- the sliced `.gcode.3mf` file;
- the print time;
- filament usage in grams: per plate, per color slot and per model, plus support, prime tower and flush;
- model sizes and plate images.

It runs in Docker on any x86-64 Linux machine. OrcaSlicer and its system profiles (hundreds of printers) are built into the image.

> This project is not affiliated with the OrcaSlicer team or with any printer vendor. OrcaSlicer is a separate open-source project; the agent only runs its command line.

## What it is for

- **Cost calculation.** We use it in a CRM for a 3D printing workshop: the CRM gets grams and hours from the agent and calculates the cost of each product.
- **Marketplace listings:** weight, size, print time and a plate image without slicing every model by hand.
- **Price quotes** for a shop or an "upload your model" form.
- **AI assistants.** Instead of reading megabytes of model files or G-code, an AI assistant calls the agent and gets a few hundred bytes of JSON with exact numbers. That saves tokens and usage limits.
- **Print planning** and comparing settings: infill, material, layer height.

## How it works

```
Your app ──HTTPS──> agent ──> OrcaSlicer CLI
  POST   /v1/jobs            file + settings → job id
  GET    /v1/jobs/<id>       queued / slicing (progress %) / done
  GET    /v1/jobs/<id>/file  sliced file; plate images at /plates/<N>.png
  DELETE /v1/jobs/<id>
```

Jobs are sliced one at a time by default, or several at once on many-core machines, as many as CPU and memory allow (`workers`, `auto_workers`); file inspections run in their own lane; the queue is stored on disk and survives restarts. Requests need an API key (`Authorization: Bearer qsl_…`); the server stores only its hash.

## Tech stack

- **Python 3.11+, standard library only**: no runtime dependencies. `http.server` for the JSON REST-style API, `zipfile` and `xml.etree` for 3MF, `tomllib` for config.
- **OrcaSlicer CLI** (Linux x86-64 AppImage) with system profiles from the OrcaSlicer sources of the same version.
- **Xvfb and Mesa** (software OpenGL): run the slicer without a display and render plate images.
- **Docker and Docker Compose** (Ubuntu 24.04 base image), **Caddy 2** for HTTPS with Let's Encrypt.
- **WireGuard and nftables** for the optional tunnel.
- **pytest and httpx** for tests, with a fake slicer.

## Requirements

| | Minimum | Recommended |
|---|---|---|
| CPU | x86-64, 2 cores | 4–8 cores with Hyper-Threading: Core i5/i7 2nd–4th gen, Xeon E5 v2–v4, Ryzen |
| RAM | 4 GB (single models) | 16 GB; 32 GB for large multi-plate projects |
| Disk | 20 GB free | SSD |
| OS | x86-64 Linux with Docker | Debian 13 or Ubuntu 24.04, no desktop environment |

ARM (Raspberry Pi etc.) is not supported. Tested on a Core i7-2600K (no AVX2) and a Core i7-3770, so older CPUs work too.

A cheap VPS is usually too weak for slicing. Our setup is a used desktop PC that does the slicing, plus the cheapest VPS that provides the domain and HTTPS and forwards requests to the PC over a WireGuard tunnel. With this setup you need no public IP address and no port forwarding on your router.

## Quick start

```bash
git clone <this repository> qabatix-slicer-agent && cd qabatix-slicer-agent
cp .env.example .env && cp config.example.toml config.toml
URL=$(curl -s https://api.github.com/repos/OrcaSlicer/OrcaSlicer/releases/latest | grep -o 'https://[^"]*Ubuntu2404[^"]*\.AppImage' | head -1)
sed -i "s|^ORCA_URL=.*|ORCA_URL=$URL|" .env
docker compose build
docker compose run --rm --no-deps qabatix-slicer --new-key   # put api_key_sha256 into config.toml
docker compose run --rm --no-deps qabatix-slicer --check
```

## Documentation (in Russian)

The detailed docs are in Russian. A browser translator or an AI assistant handles them well.

| File | Contents |
|---|---|
| [docs/install.md](docs/install.md) | installation, API key, HTTPS, remote access options (LAN only, PC + VPS tunnel, port forwarding, server with a domain), updates, troubleshooting, security |
| [docs/hardware.md](docs/hardware.md) | requirements, suitable CPUs, building a cheap slicing PC, why not a VPS |
| [docs/api.md](docs/api.md) | API reference, `curl` and Python examples, using the results |
| [docs/tested.md](docs/tested.md) | test results on real models and hardware |
| [CHANGELOG.md](CHANGELOG.md) | version history |
| [SECURITY.md](SECURITY.md) | reporting vulnerabilities |
| [CONTRIBUTING.md](CONTRIBUTING.md) | how to contribute |

## Contributing

Ideas, bug reports, hardware and printer test reports, code and **translations** are welcome. Ask questions and share ideas in [Discussions](https://github.com/The88788/QABATIX-Slicer-Agent-for-OrcaSlicer/discussions); report bugs in [Issues](https://github.com/The88788/QABATIX-Slicer-Agent-for-OrcaSlicer/issues). English and Russian are both fine. To translate a document, add a copy with a language suffix, for example `docs/install.en.md`.

Report security issues privately: **Security → Report a vulnerability**.

## Author

Website and contacts: [the88788.com](https://the88788.com). The author can do custom development of the agent and can help import server hardware from China (new and used boards, CPUs and memory).

## License

[MIT](LICENSE). OrcaSlicer is licensed separately under AGPL-3.0. This repository contains no OrcaSlicer code: the official release is downloaded from GitHub when the image is built.
