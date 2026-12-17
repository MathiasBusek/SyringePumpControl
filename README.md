# Syringe Pump Control

Python desktop controller for the World Precision Instruments AL‑1000. The Qt version's manual controls, group operations, live counters, and CSV scheduler are available in one window.

## Run on Windows

Extract the ZIP and open PowerShell in the extracted `SyringePumpControl` folder. Use a standard Python 3.10+ installation with Tcl/Tk.

```powershell
python app.py
```

The app opens full-screen on **Overview**. Select **Setup** to choose Simulation or Serial, a port, baud rate and the scan range. Select **Done → Connect → Scan**. The first tab lists detected pumps. Tap a row to open the corresponding **Pump** tab. Arrows page through additional tabs on smaller displays. **Scheduler** stays at the right. **Stop all**, **Activity**, and **Exit** stay at the bottom, including while editing. Tap a status message for the full activity log.

Simulation is selected by default. Simulated pumps **00** and **02** use µL and mL respectively. Try the individual controls or switch to **Scheduler**, load `example_schedule.csv`, and select **Run**. You can return to Overview to watch the counters during a run. The serial dependency is optional in simulation.

## Raspberry Pi touchscreen

Copy the whole extracted folder to Raspberry Pi OS with a desktop and Python 3.10 or later. Open a terminal in that folder and run

```bash
sudo apt update
sudo apt install python3-tk python3-serial
python3 app.py
```

Tap a value to open the built-in keypad. The first digit replaces the selected value. **Cancel** discards the edit. **Done** returns the draft to its field. Tap **Apply** to send that setting to its pump. Drafts stay on their respective tabs. Tap a unit or direction to open the picker. The time keypad includes h, m and s. The serial port field opens a text keyboard. These controls work with the system keyboard disabled. File selection and CSV filenames use the operating system's file dialogs.

Use **Esc** to dismiss the current editor or return to a fixed-size window. **F11** toggles full-screen mode.

## Serial connection

For bench hardware, install pySerial into the same Python environment.

```powershell
python -m pip install -r requirements.txt
python app.py
```

Choose **Setup → Mode → Serial** by tapping the current mode. Use **List ports** or enter the RS‑232 adapter's port, then choose the pump's baud rate. The default is **19200**, matching the Qt application. The port uses 8 data bits, no parity, one stop bit, and flow control off. Connect and scan the desired address range. The software expects pumps already configured in **Basic Mode** using normal addressed communications. Scanning queries status and settings without changing the saved communication mode.

## Manual and group controls

- Select a pump address to read its status, syringe inside diameter, flow rate, target volume, direction, and both accumulated volume counters. **Read** refreshes its settings from the device. Each **Apply** action verifies the change by reading the value back.
- Target volume uses the unit reported by the selected pump. The diameter setting can change that unit. Use **Start** to run the pump's stored program from phase 1, or **Resume** after a pause. A target volume of zero enables continuous pumping for that phase and requires an explicit confirmation.
- **Stop** halts a running program and typically leaves it paused. Use **End pause** to clear that paused run before editing. Changes apply while stopped and require a separate Start. Progress estimates use the selected direction's counter difference since the app started the run.
- **Start all** checks the discovered pumps before issuing addressed start commands. **Stop all** tries each discovered pump and reports any unverified stop. Group commands are sent sequentially. Group direction and legacy rates require stopped pumps.
- **Legacy rate** previews the Qt application's diameter-based estimate, `0.035 × inside diameter²` in mL/min. Check the syringe-specific limits in the manual before applying it as a rate target.

## CSV schedules

The six columns remain in the original order. They are elapsed time, pump address, target volume, flow rate, rate unit, and direction. Times may be seconds (`30`) or formatted durations (`1h2m3s`). Rates accept `UM`, `MM`, `UH`, and `MH` or the original codes `0`–`3`. Directions accept `INF`/`WDR` or `0`/`1`. Every scheduled row requires a positive rate and target.

New rows use mL by default. The scheduler converts to the pump's reported unit and rejects any target that exceeds the pump's numeric precision. A row marked `native` sends its target in the pump's own unit. The loader recognizes the trailing comma written by the old Qt exporter and imports its bare volumes as native values, matching what the old scheduler sent to `VOL`. For manually prepared legacy files without that trailing comma, add ` native` to any target intended to be sent in pump units. Review every row before running. The first populated row now executes, including a row at time zero. An old blank or time-only zero marker is skipped.

Schedule preflight requires each target pump to be stopped, with **RATE in phase 1** and **STOP in phase 2**. The app reads those functions and selects phase 1 without rewriting the phase functions. Each row applies and verifies its settings before starting. The pump retains the last settings written to it. Pumps at the same offset receive sequential commands and can run concurrently. A later row for the same pump requires that its preceding program has stopped. A run ends when the last scheduled programs report stopped. Cancelling or aborting attempts to stop every pump started by the schedule. The elapsed time uses the host's monotonic clock and is subject to serial and device latency.

## Verification and next improvements

Windows validation covered the desktop workflow in simulation and automated tests for addressed framing, timeouts, command ordering, unit changes, Qt CSV compatibility, and schedule execution and cancellation. The simulator represents two basic RATE/STOP pumps. The physical RS‑232 path requires a bench check with the actual pump and adapter, including a controlled water run and verification of the pump's delivered volume and Stop behavior.

- **Safe Mode support.** Add CRC checking, periodic communication, and automatic alarm processing. Basic Mode can leave a moving pump running after a cable disconnect or host failure. Keep the local stop control available during bench operation. An unverified Stop in the app requires local verification.
- **Exportable run records.** Save timestamped pump acknowledgements, scheduled settings, and final counters for reviewing experiments. The Activity window records events for the open session.
- **Syringe profiles.** Replace the legacy rate estimate with validated limits tied to a specific syringe manufacturer, model, and measured diameter.

Run the automated checks with `python -m unittest discover -s tests -v`.

Protocol references [WPI AL‑1000 instruction manual, printed pp. 29–39](https://www.wpi-europe.com/downloads/content/AL-1000_IM.pdf#page=33) and [pySerial API](https://pyserial.readthedocs.io/en/latest/pyserial_api.html).
