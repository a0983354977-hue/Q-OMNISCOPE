OPENQASM 2.0;
include "qelib1.inc";
qreg q[4];
qreg r[4];
creg c[8];
// custom gate with a parameter used twice in its body
gate phase_shift(theta) a {
  u1(theta/2) a;
  u1(theta/2) a;
}
// whole-register broadcast and zipped multi-register application
h q;
cx q,r;
phase_shift(pi/2) q[1];
reset q[3];
measure q[0]->c[0];
measure r[0]->c[4];
