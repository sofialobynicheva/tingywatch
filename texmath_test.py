#!/usr/bin/env python3
"""Tests for texmath.py, with formulas copied from the offline Wikipedia's alttext.
Run: python3 texmath_test.py   (works on the Mac, no hardware needed)"""
from texmath import tex_to_text

CASES = [
    # quadratic formula
    (r"{\displaystyle \textstyle ax^{2}+bx+c=0}", "ax²+bx+c = 0"),
    (r"{\displaystyle x={\frac {-b\pm {\sqrt {b^{2}-4ac}}}{2a}},}", "x = (−b±√(b²−4ac))/(2a),"),
    (r"{\displaystyle x_{1}={\frac {-b+{\sqrt {b^{2}-4ac}}}{2a}},\qquad x_{2}={\frac {-b-{\sqrt {b^{2}-4ac}}}{2a}}.}",
     "x₁ = (−b+√(b²−4ac))/(2a), x₂ = (−b−√(b²−4ac))/(2a)."),
    (r"{\displaystyle a\neq 0}", "a ≠ 0"),
    (r"{\displaystyle \textstyle \Delta =b^{2}-4ac}", "Δ = b²−4ac"),
    # Euler
    (r"{\displaystyle e^{i\pi }+1=0}", "e^(iπ)+1 = 0"),
    (r"{\displaystyle e^{ix}=\cos x+i\sin x}", "eⁱˣ = cos x+i sin x"),
    (r"{\displaystyle i^{2}=-1}", "i² = −1"),
    # Pythagoras
    (r"{\displaystyle a^{2}+b^{2}=c^{2}.}", "a²+b² = c²."),
    # Schrödinger
    (r"{\displaystyle i\hbar {\frac {d}{dt}}|\Psi \rangle ={\hat {H}}|\Psi \rangle }",
     "iħ(d/dt)|Ψ⟩ = Ĥ|Ψ⟩"),
    (r"{\displaystyle G_{\mu \nu }+\Lambda g_{\mu \nu }={\kappa }T_{\mu \nu }}",
     "G_(μν)+Λg_(μν) = κT_(μν)"),
    # integrals / calculus
    (r"{\displaystyle \int _{a}^{b}f'(t)\,dt=f(b)-f(a)}", "∫_a^b f′(t) dt = f(b)−f(a)"),
    (r"{\displaystyle \sin \left(x^{2}\right)+2x^{2}\cos \left(x^{2}\right)}", "sin (x²)+2x² cos (x²)"),
    (r"{\displaystyle {\textbf {F}}={\frac {d\mathbf {p} }{dt}}}", "F = dp/dt"),
    (r"{\textstyle {\frac {1}{2}}mv^{2}}", "½mv²"),
    (r"{\displaystyle E_{\text{kin}}\propto mv^{2}}", "Eₖᵢₙ ∝ mv²"),
    (r"{\displaystyle \sum _{n=1}^{\infty }{\frac {1}{n^{2}}}={\frac {\pi ^{2}}{6}}}", "∑_(n=1)^∞ 1/n² = π²/6"),
    # matrix
    (r"{\displaystyle {\begin{bmatrix}1&9&-13\\20&5&-6\end{bmatrix}}}", "[1 9 −13; 20 5 −6]"),
    (r"{\displaystyle \det(\lambda I-A)}", "det (λI−A)"),
    # Ohm
    (r"{\displaystyle \mathbf {J} =\sigma \mathbf {E} ,}", "J = σE,"),
    # Maxwell (differential form, as Wikipedia writes it)
    (r"{\displaystyle {\begin{aligned}\nabla \cdot \mathbf {E} \,\,\,&={\frac {\rho }{\varepsilon _{0}}}\\\nabla \cdot \mathbf {B} \,\,\,&=0\\\nabla \times \mathbf {E} &=-{\frac {\partial \mathbf {B} }{\partial t}}\end{aligned}}}",
     "∇·E = ρ/ε₀\n∇·B = 0\n∇×E = −∂B/∂t"),
    # cases (absolute value)
    (r"{\displaystyle |x|={\begin{cases}x,&{\text{if }}x\geq 0\\-x,&{\text{if }}x<0.\end{cases}}}",
     "|x| =\n{ x, if x ≥ 0\n{ −x, if x < 0."),
    # from the sweep of real articles
    (r"{\displaystyle {\mathsf {NP}}\not \subseteq {\mathsf {P/poly}}}", "NP ⊈ P/poly"),
    (r"{\displaystyle \textstyle h(x)={\frac {f(x)}{g(x)}}}", "h(x) = f(x)/g(x)"),
    (r"{\displaystyle k={\sqrt {1-{\frac {L_{\text{sc}}}{L_{\text{oc}}}}}}}", "k = √(1−L_(sc)/L_(oc))"),
    (r"{\displaystyle (\mathbf {X} -\mathbf {M} )^{T}A^{\dagger }}", "(X−M)ᵀA^†"),
    (r"{\displaystyle a\bmod n}", "a mod n"),
    # roots
    (r"{\displaystyle {\sqrt[{3}]{8}}=2}", "∛8 = 2"),
    (r"{\displaystyle {\sqrt {2}}}", "√2"),
]

fails = 0
for tex, want in CASES:
    got = tex_to_text(tex)
    if got != want:
        fails += 1
        print(f"FAIL {tex}\n   want {want!r}\n   got  {got!r}")
print(f"{len(CASES) - fails}/{len(CASES)} passed")
raise SystemExit(1 if fails else 0)
