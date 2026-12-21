# VCO TB Generator 1.2.2

- Register codes are Maestro global variables in every newly created TB, including standalone `create_new` specs.
  Designers change a code once in the Variables view; the register instances and every test use it. A code sweep
  sweeps the global variable. Update the HB fundamental guess when a code moves the frequency far.
- The FoM output is positive (20log10(f0/offset) - PN - 10log10(Pdc/mW)) and matches VCO Design Studio.
- No source is placed for a request driver whose net is not a DUT port, such as `VDC` of a core without a bias pin.
- Replacing a TB keeps the results of its Maestro histories (renamed to `maestro-replaced-<timestamp>`). A lock on
  any result root stops the replacement before anything moves; a failure restores every renamed folder.
- A second launch reuses the open editor window and keeps edited HB / Noise settings.
