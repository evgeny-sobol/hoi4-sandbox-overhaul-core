## Rule: Compile after HSL source changes

After any create, edit, or delete of files with extensions `.include`, `.hsl`, or `.hml` in this repository, run the compiler before finishing the task.

Use a single PowerShell session (activation does not persist across separate shells):

```powershell
cd $env:USERPROFILE\Repos\HoI4\hsl
.\venv\Scripts\activate
python .\compiler.py "$env:USERPROFILE\Documents\Paradox Interactive\Hearts of Iron IV\mod\_sandbox" "C:\Games\Steam\steamapps\common\Hearts of Iron IV"
```

`_sandbox-r56` keeps one tree the compiler cannot build: `common/national_focus/romania_ttbe.include.vanilla` (Rt56 does not ship that vanilla file). After a change to it, to a `.hml` file of that mod or to the vanilla tree, also run from the core repository, and check with `--check`:

```powershell
cd $env:USERPROFILE\Repos\HoI4\sandbox-mod-core
$mod = "$env:USERPROFILE\Documents\Paradox Interactive\Hearts of Iron IV\mod\_sandbox-r56"
python tools\compile_hand_copy.py $mod "C:\Games\Steam\steamapps\common\Hearts of Iron IV"
python tools\compile_hand_copy.py $mod "C:\Games\Steam\steamapps\common\Hearts of Iron IV" --check
```

- Do not skip this step after a batch of related source edits; one compile at the end of the batch is enough.
- If the compiler fails, fix the source and run the same commands again.
- Do not treat generated/output files as a substitute for compiling from `.include` / `.hsl` / `.hml`.
