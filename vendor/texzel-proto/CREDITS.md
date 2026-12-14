# Credits

## Code

texzel-proto is original work of this project. It uses these packages at run time:

| Package | Licence | Used for |
|---|---|---|
| pydantic | MIT | The message models, validation and the generated JSON Schemas. |

The tests also use pytest (MIT) and jsonschema (MIT).

## Device profiles

The files in `devices/` describe hardware from other makers, so the Texzel server and the firmware know what each board can do. They hold facts about the hardware (pins, sample rates, microphones). They contain no code or text from those makers.

| Folder | Hardware |
|---|---|
| `devices/omi/` | Omi DevKit 1, DevKit 2 and CV1 wearables, made by Based Hardware. |
| `devices/seeed/` | Seeed Studio reSpeaker Clip and XIAO ESP32S3 Sense. |
| `devices/espressif/` | Espressif ESP32-S3 development boards. |

## Test data

The fixtures in `fixtures/` and the simulator in `src/texzel_proto/sim/` use made up device ids, times and names. No real person, device address or recording is in them.
