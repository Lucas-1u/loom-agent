export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

export interface MeshTriangle {
  a: Vec3;
  b: Vec3;
  c: Vec3;
  normal: Vec3;
}

export interface ParsedMesh {
  triangles: MeshTriangle[];
  center: Vec3;
  radius: number;
  size: Vec3;
}

function computeNormal(a: Vec3, b: Vec3, c: Vec3): Vec3 {
  const ux = b.x - a.x;
  const uy = b.y - a.y;
  const uz = b.z - a.z;
  const vx = c.x - a.x;
  const vy = c.y - a.y;
  const vz = c.z - a.z;
  const nx = uy * vz - uz * vy;
  const ny = uz * vx - ux * vz;
  const nz = ux * vy - uy * vx;
  const len = Math.hypot(nx, ny, nz) || 1;
  return { x: nx / len, y: ny / len, z: nz / len };
}

export function finalizeMesh(triangles: MeshTriangle[]): ParsedMesh {
  if (triangles.length === 0) {
    return { triangles: [], center: { x: 0, y: 0, z: 0 }, radius: 1, size: { x: 0, y: 0, z: 0 } };
  }
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (const t of triangles) {
    for (const p of [t.a, t.b, t.c]) {
      if (p.x < minX) minX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.z < minZ) minZ = p.z;
      if (p.x > maxX) maxX = p.x;
      if (p.y > maxY) maxY = p.y;
      if (p.z > maxZ) maxZ = p.z;
    }
  }
  const center = { x: (minX + maxX) / 2, y: (minY + maxY) / 2, z: (minZ + maxZ) / 2 };
  const size = { x: maxX - minX, y: maxY - minY, z: maxZ - minZ };
  const radius = Math.max(0.001, Math.hypot(size.x, size.y, size.z) / 2);
  return { triangles, center, radius, size };
}

export function parseStlBuffer(buffer: ArrayBuffer): ParsedMesh {
  const view = new DataView(buffer);
  const isLikelyBinary = buffer.byteLength >= 84 && 84 + view.getUint32(80, true) * 50 === buffer.byteLength;

  if (isLikelyBinary) {
    const count = Math.min(view.getUint32(80, true), 45_000);
    const tris: MeshTriangle[] = [];
    let offset = 84;
    for (let i = 0; i < count; i++) {
      offset += 12; // skip header normal, compute cleanly from vertices
      const a = { x: view.getFloat32(offset, true), y: view.getFloat32(offset + 4, true), z: view.getFloat32(offset + 8, true) };
      const b = { x: view.getFloat32(offset + 12, true), y: view.getFloat32(offset + 16, true), z: view.getFloat32(offset + 20, true) };
      const c = { x: view.getFloat32(offset + 24, true), y: view.getFloat32(offset + 28, true), z: view.getFloat32(offset + 32, true) };
      offset += 38;
      tris.push({ a, b, c, normal: computeNormal(a, b, c) });
    }
    return finalizeMesh(tris);
  }

  const text = new TextDecoder().decode(buffer);
  const verts: Vec3[] = [];
  const re = /vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    verts.push({ x: Number(m[1]), y: Number(m[2]), z: Number(m[3]) });
  }
  const tris: MeshTriangle[] = [];
  for (let i = 0; i + 2 < verts.length; i += 3) {
    tris.push({ a: verts[i], b: verts[i + 1], c: verts[i + 2], normal: computeNormal(verts[i], verts[i + 1], verts[i + 2]) });
  }
  return finalizeMesh(tris);
}

export function parseObjText(text: string): ParsedMesh {
  const verts: Vec3[] = [];
  const tris: MeshTriangle[] = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("v ")) {
      const p = line.split(/\s+/);
      verts.push({ x: Number(p[1]), y: Number(p[2]), z: Number(p[3]) });
    } else if (line.startsWith("f ")) {
      const idx = line
        .slice(2)
        .trim()
        .split(/\s+/)
        .map((tok) => Number(tok.split("/")[0]) - 1)
        .filter((n) => n >= 0 && n < verts.length);
      for (let i = 1; i + 1 < idx.length; i++) {
        const a = verts[idx[0]], b = verts[idx[i]], c = verts[idx[i + 1]];
        tris.push({ a, b, c, normal: computeNormal(a, b, c) });
      }
    }
  }
  return finalizeMesh(tris);
}

/** Procedural DN80 PN16 Pipe Flange (OD 200mm, Hub 125mm, Bore 88mm, Height 42mm) for Showcase mode. */
export function buildDemoFlangeMesh(): ParsedMesh {
  const tris: MeshTriangle[] = [];
  const addQuad = (p1: Vec3, p2: Vec3, p3: Vec3, p4: Vec3) => {
    tris.push({ a: p1, b: p2, c: p3, normal: computeNormal(p1, p2, p3) });
    tris.push({ a: p1, b: p3, c: p4, normal: computeNormal(p1, p3, p4) });
  };
  const addRing = (rIn: number, rOut: number, z0: number, z1: number, segs: number) => {
    for (let i = 0; i < segs; i++) {
      const t0 = (i / segs) * Math.PI * 2;
      const t1 = ((i + 1) / segs) * Math.PI * 2;
      const c0 = Math.cos(t0), s0 = Math.sin(t0), c1 = Math.cos(t1), s1 = Math.sin(t1);
      const bo0 = { x: rOut * c0, y: rOut * s0, z: z0 }, bo1 = { x: rOut * c1, y: rOut * s1, z: z0 };
      const to0 = { x: rOut * c0, y: rOut * s0, z: z1 }, to1 = { x: rOut * c1, y: rOut * s1, z: z1 };
      const bi0 = { x: rIn * c0, y: rIn * s0, z: z0 }, bi1 = { x: rIn * c1, y: rIn * s1, z: z0 };
      const ti0 = { x: rIn * c0, y: rIn * s0, z: z1 }, ti1 = { x: rIn * c1, y: rIn * s1, z: z1 };
      addQuad(bo0, bo1, to1, to0); // outer wall
      addQuad(bi1, bi0, ti0, ti1); // inner bore wall
      addQuad(to0, to1, ti1, ti0); // top face
      addQuad(bi0, bi1, bo1, bo0); // bottom face
    }
  };
  addRing(44, 100, 0, 20, 32); // Flange plate (OD=200mm, ID=88mm, t=20mm)
  addRing(44, 62.5, 20, 42, 28); // Raised neck hub (OD=125mm, H=42mm)
  // 8 bolt-boss collars around K=160mm pitch circle (R=80mm)
  for (let b = 0; b < 8; b++) {
    const ang = (b / 8) * Math.PI * 2;
    const cx = 80 * Math.cos(ang), cy = 80 * Math.sin(ang);
    const segs = 10;
    for (let i = 0; i < segs; i++) {
      const t0 = (i / segs) * Math.PI * 2, t1 = ((i + 1) / segs) * Math.PI * 2;
      const r = 9;
      const p0 = { x: cx + r * Math.cos(t0), y: cy + r * Math.sin(t0), z: 20 };
      const p1 = { x: cx + r * Math.cos(t1), y: cy + r * Math.sin(t1), z: 20 };
      const p2 = { x: cx + r * Math.cos(t1), y: cy + r * Math.sin(t1), z: 23 };
      const p3 = { x: cx + r * Math.cos(t0), y: cy + r * Math.sin(t0), z: 23 };
      addQuad(p0, p1, p2, p3);
    }
  }
  return finalizeMesh(tris);
}
