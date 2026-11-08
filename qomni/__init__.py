"""Q-OMNISCOPE v0.6 - quantum circuit optimization pipeline.

Language roles:
  Python : math & ecosystem bridge (PyZX / Quartz / Qiskit / MQT QCEC / Z3)
  Rust   : performance core (candidate ranking + egglog equality saturation)
  Nim    : CLI & workflow entry point

v0.5 adds Engine 04 (egglog E-graph equality saturation in the Rust core,
exposed over the FFI bridge) and Engine 08 (Z3 SMT constraint solving for
hardware-bound candidate selection). QCEC remains the final judge.
"""

__version__ = "0.6.0"
