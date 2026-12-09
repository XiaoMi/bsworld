# Bumble Host samples

Each sample uses Bumble directly, and each Host works like a device of its own. The shared launcher, [runtime.py](runtime.py), starts the BabbleSim PHY, powers on each Bumble Device in its Controller's thread on the Controller's `host_port()`, and runs that Host's program there with `RadioController.call()`. The programs cooperate only over the air; each prints what it checked. [serve.py](serve.py) is separate: it [serves Hosts in other processes](../README.md#serve-hci-to-other-processes).

## Run a sample

In a repository checkout, run the following from `components/bscontroller` to install the local packages with the Bumble extra.

```sh
python -m pip install -e ../bs2g4phy -e ../bsclock -e '.[bumble]'
```

If using the released source distribution, run `python -m pip install '.[bumble]'` from its extracted root. Run the sample from the same directory with `BSIM_OUT_PATH` pointing to your BabbleSim build. See [Install the Python package](../README.md#install-the-python-package) for the native build steps.

```sh
export BSIM_OUT_PATH=/path/to/babblesim/build
python -m samples.advertise_scan
```

The sample prints the JSON results of its Hosts, by device name, on success. Use `--bsim-dir` to override `BSIM_OUT_PATH` and `--timeout` to set the time limit in simulation seconds, including Host initialization. The default is 30.

## Scenarios

| Command | Scenario and checks |
|---|---|
| `python -m samples.advertise_scan` | An observer discovers a broadcaster. |
| `python -m samples.scan_adv` | Three devices advertise and scan concurrently. Each receives advertisements from the other two. |
| `python -m samples.advertising_coding_selection` | Advertise with S=2 on the primary PHY and S=8 on the secondary PHY, then check both in the scan report. |
| `python -m samples.periodic` | An observer keeps two independent periodic advertising synchronizations and receives data from both. |
| `python -m samples.broadcast_iso` | One broadcaster sends two BIS streams to two synchronized receivers. The sample checks every SDU byte for byte. |
| `python -m samples.gatt` | A Central discovers a Battery Service, reads its value and receives a notification. |
| `python -m samples.central_multilink` | One Central keeps three Peripheral connections and verifies GATT reads and notifications on every link. Use `--peripherals N` to change the number of Peripherals. |
| `python -m samples.connected_iso` | Create one CIS over an ACL connection and exchange an ISO SDU in each direction. |
| `python -m samples.connection_subrating` | Negotiate a subrate factor of three and read the Battery Service. |
| `python -m samples.frame_space_update` | Negotiate a 200 µs LE 1M frame space from Central to Peripheral, then discover services. |
| `python -m samples.connection_rate` | Reduce the connection interval to 5 ms and run GATT on the updated link. |
| `python -m samples.sleep_clock_accuracy` | Read the peer's SCA before and after it improves its clock accuracy. |
| `python -m samples.power_control` | Read the peer's transmit power and receive a path loss zone report. |
| `python -m samples.flushable_acl` | Queue two ATT writes, let the flushable packet expire, and check delivery and HCI credits. |
| `python -m samples.host_flow_control` | Give the Controller two 20-octet Host buffers with Controller to Host flow control on, and hold both while subscribing. Three 200-octet notifications fill the Controller's two receive buffers, and the peer's Link Layer waits for the third to be acknowledged. Then return the buffers and check the fragmented values. |
| `python -m samples.public_key_validation` | Read the local P-256 public key and check rejection of an invalid peer public key. |

`broadcast_iso` accepts `--encrypted`, `--framed`, `--phy 1|2|3` (1M, 2M, Coded; default 2) and `--receivers N` (default 2).

## Logs

Use `--log-dir /tmp/bscontroller-samples` to keep artifacts. Each run writes to its own subdirectory and prints it as `Logs: <path>`. Each Controller writes `<name>.snoop` (HCI BTSnoop) and `<name>.pcapng` (radio), named after its device, for example `advertiser.snoop` and `observer.pcapng` in `advertise_scan`. `ellisys.bttrp` holds the shared Ellisys trace and `phy.log` the PHY process output. See [HCI and Radio Captures](../README.md#hci-and-radio-captures) for the capture formats.

Use `devices.json` to look up names, addresses and capture files by PHY device ID. A successful run also saves `result.json`.
