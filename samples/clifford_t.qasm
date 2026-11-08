OPENQASM 2.0;
include "qelib1.inc";
qreg q[3];
creg c[3];
// identity blocks that must vanish: h-h, s-sdg, cx-cx
h q[2];
h q[2];
s q[1];
sdg q[1];
cx q[0],q[1];
cx q[0],q[1];
// phase fusion: t;t -> s, then 4x t -> z
t q[0];
t q[0];
t q[1];
t q[1];
t q[1];
t q[1];
// Z on a CX control commutes; the pair must fuse to identity
cx q[1],q[2];
z q[1];
z q[1];
cx q[2],q[0];
z q[2];
ccz q[0],q[1],q[2];
h q[1];
cx q[0],q[2];
h q[1];
measure q[0]->c[0];
measure q[1]->c[1];
measure q[2]->c[2];
