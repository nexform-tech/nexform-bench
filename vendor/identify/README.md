# Bundled identification tool

`10_identify` is the LiteArm dynamics identification executable from
`litearm-cpp` (commit `135b655`, build `build-ident/`). It is bundled so the
standalone binary can run the `service.identify` item without a C++ toolchain.

It links only the base Linux system libraries (`libstdc++`, `libm`, `libgcc_s`,
`libc`). The arm probe, reset and enable steps now use `litearm-python` instead
of the `litearm-cpp` CLI, so only this one executable is required.

Replace this file when the identification algorithm changes, and keep the
commit id above in sync with the source.
