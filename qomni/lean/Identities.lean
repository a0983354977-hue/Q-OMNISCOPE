/-!
Q-OMNISCOPE v0.5 — Engine 06: formally verified gate identities.

All matrices are exact Gaussian integers `GI = ℤ[i]` (pairs of `Int`),
so every entry is decidable and every proof below is checked by the
Lean kernel via `decide` — no axioms, no `native_decide`, no mathlib.

Scope note (honest boundary): gates whose entries leave ℤ[i] — H
(needs 1/√2) and T/tdg (needs e^{iπ/4}) — are NOT representable here.
The proved set is the Gaussian-integer subgroup: X, Y, Z, S, Sdg, CX,
CZ, SWAP and their composite identities. These are exactly the
rewrite axioms the Rust eqsat engine may apply, restricted to the
fragment it can encode.
-/

/-- Gaussian integer `a + b·i`. -/
structure GI where
  re : Int
  im : Int
deriving DecidableEq, Repr

namespace GI

def zero : GI := ⟨0, 0⟩
def one  : GI := ⟨1, 0⟩
def i    : GI := ⟨0, 1⟩
def negI : GI := ⟨0, -1⟩
def negOne : GI := ⟨-1, 0⟩

instance : Zero GI := ⟨zero⟩
instance : One GI := ⟨one⟩
instance : Inhabited GI := ⟨zero⟩
instance : Add GI := ⟨fun a b => ⟨a.re + b.re, a.im + b.im⟩⟩
instance : Neg GI := ⟨fun a => ⟨-a.re, -a.im⟩⟩
instance : Sub GI := ⟨fun a b => ⟨a.re - b.re, a.im - b.im⟩⟩
instance : Mul GI :=
  ⟨fun a b => ⟨a.re * b.re - a.im * b.im, a.re * b.im + a.im * b.re⟩⟩

end GI

open GI

/-- Matrices as row-major lists of Gaussian integers. -/
abbrev Mat := List (List GI)

def colAt (B : Mat) (j : Nat) : List GI :=
  B.map fun r => r.getD j zero

def dot (u v : List GI) : GI :=
  (List.zipWith (fun a b => a * b) u v).sum

def matMul (A B : Mat) : Mat :=
  A.map fun row =>
    (List.range (B[0]?.map List.length |>.getD 0)).map fun j =>
      dot row (colAt B j)

def eye (n : Nat) : Mat :=
  List.ofFn (fun i : Fin n =>
    (List.ofFn (fun j : Fin n => if i = j then one else zero) : List GI))

-- ---------------------------------------------------------------------------
-- Gate definitions (basis order |00⟩,|01⟩,|10⟩,|11⟩ for two qubits)
-- ---------------------------------------------------------------------------

def X2 : Mat := [[zero, one], [one, zero]]
def Y2 : Mat := [[zero, negI], [i, zero]]
def Z2 : Mat := [[one, zero], [zero, negOne]]
def S2 : Mat := [[one, zero], [zero, i]]
def Sdg2 : Mat := [[one, zero], [zero, negI]]

/-- CX = |0⟩⟨0|⊗I + |1⟩⟨1|⊗X -/
def CX4 : Mat :=
  [[one, zero, zero, zero],
   [zero, one, zero, zero],
   [zero, zero, zero, one],
   [zero, zero, one, zero]]

/-- CZ = diag(1,1,1,-1) -/
def CZ4 : Mat :=
  [[one, zero, zero, zero],
   [zero, one, zero, zero],
   [zero, zero, one, zero],
   [zero, zero, zero, negOne]]

/-- SWAP -/
def SWAP4 : Mat :=
  [[one, zero, zero, zero],
   [zero, zero, one, zero],
   [zero, one, zero, zero],
   [zero, zero, zero, one]]

/-- X on the control qubit (X ⊗ I): flips q0, swaps |00⟩↔|10⟩, |01⟩↔|11⟩ -/
def XC4 : Mat :=
  [[zero, zero, one, zero],
   [zero, zero, zero, one],
   [one, zero, zero, zero],
   [zero, one, zero, zero]]

/-- X on the target qubit (I ⊗ X): flips q1, swaps |00⟩↔|01⟩, |10⟩↔|11⟩ -/
def XT4 : Mat :=
  [[zero, one, zero, zero],
   [one, zero, zero, zero],
   [zero, zero, zero, one],
   [zero, zero, one, zero]]

/-- Z on the control qubit (Z ⊗ I): diag(1,1,-1,-1) -/
def ZC4 : Mat :=
  [[one, zero, zero, zero],
   [zero, one, zero, zero],
   [zero, zero, negOne, zero],
   [zero, zero, zero, negOne]]

/-- Z on the target qubit (I ⊗ Z): diag(1,-1,1,-1) -/
def ZT4 : Mat :=
  [[one, zero, zero, zero],
   [zero, negOne, zero, zero],
   [zero, zero, one, zero],
   [zero, zero, zero, negOne]]

-- ---------------------------------------------------------------------------
-- Machine-checked theorems (kernel `decide`, zero axioms)
-- ---------------------------------------------------------------------------

theorem x_involutive : matMul X2 X2 = eye 2 := by decide

theorem y_involutive : matMul Y2 Y2 = eye 2 := by decide

theorem z_involutive : matMul Z2 Z2 = eye 2 := by decide

theorem s_sdg_cancel : matMul S2 Sdg2 = eye 2 := by decide

theorem cx_involutive : matMul CX4 CX4 = eye 4 := by decide

theorem cz_involutive : matMul CZ4 CZ4 = eye 4 := by decide

theorem swap_involutive : matMul SWAP4 SWAP4 = eye 4 := by decide

/-- CX conjugates X-on-control into X⊗X (bit-flip propagation). -/
theorem cx_xc_cx :
    matMul CX4 (matMul XC4 CX4) = matMul XC4 XT4 := by decide

/-- X on the CX target commutes with CX. -/
theorem cx_xt_commute :
    matMul CX4 (matMul XT4 CX4) = XT4 := by decide

/-- Z on either CZ qubit commutes (CZ is diagonal). -/
theorem cz_zc_commute :
    matMul CZ4 (matMul ZC4 CZ4) = ZC4 := by decide

theorem cz_zt_commute :
    matMul CZ4 (matMul ZT4 CZ4) = ZT4 := by decide

/-- Z on the CX control commutes with CX (diagonal on control). -/
theorem cx_zc_commute :
    matMul CX4 (matMul ZC4 CX4) = ZC4 := by decide

#print axioms x_involutive
#print axioms cx_xc_cx
