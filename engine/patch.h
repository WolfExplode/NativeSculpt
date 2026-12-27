// NativeSculpt - GPL-3.0-or-later
// Remeshing again after something was sculpted, in place: the time it takes follows from how much was sculpted, not from
// the size of the mesh. The result is that of Remesher::make() with an old lattice.
//
// Chunks keep their ranges of faces and vertices. What a patch removes leaves empty places there, and what it adds goes
// into these, then into new chunks at the end (see Level::loose). Everything is worked out first, so that a patch that
// turns out not to be possible leaves nothing behind. Only then the chunks and blocks it touches are saved for undo
// and changed.
#pragma once

static const V3 NOWHERE{1e18f, 1e18f, 1e18f};  // where empty vertices are: no brush gets there

// Make the lattice of a level that was just remeshed ready for patches.
static void enliven(Level &X) {
  Dyna &D = *X.dyn;
  const int nb = D.nb = (int)D.base.n - 1;
  D.live = true;
  D.idEnd = X.nv;
  const size_t more = nb / 8 + 4096;
  D.at.alloc(nb, more); D.start.alloc(nb, more); D.cnt.alloc(nb, more); D.room.alloc(nb, more); D.loc.alloc(nb, more); D.loc2.alloc(nb, more);
  D.cell.alloc(X.nv, X.more(X.nv));
  D.flag.zalloc(X.nv, X.more(X.nv));
  D.seen.zalloc(D.top.n);
  pblocks((int64_t)D.top.n, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) if (D.top[i] >= 0) D.at[D.top[i]] = (int)i; });
  pfor(nb, 64, [&](int b) {
    D.start[b] = D.base[b];
    D.cnt[b] = D.room[b] = D.base[b + 1] - D.base[b];
    D.loc[b] = D.loc2[b] = -1;
    if (!D.cnt[b]) return;
    const uint16_t *f = D.first.p + (size_t)b * 512;
    for (int c = 0; c < 512; c++)
      for (int k = f[c], e = c < 511 ? f[c + 1] : D.cnt[b]; k < e; k++) D.cell[D.id[D.start[b] + k]] = (uint32_t)b * 512 + c;
  });
  X.vn.alloc(X.nv, X.more(X.nv));
  pblocks(X.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) X.vn[v] = (uint8_t)std::min(255, X.vfo[v + 1] - X.vfo[v]); });
  for (auto &k : X.ch) { k.r0 = X.vfo[k.v0]; k.room = X.vfo[k.v1] - k.r0; }
  X.vfEnd = X.nc;
  std::fill(X.since.begin(), X.since.end(), 0);
}

// What a chunk draws and shares follows from its faces and rows.
static void relink(Level &B, int ci) {
  Chunk &c = B.ch[ci];
  c.foreign.clear(); c.owners.clear(); c.outer.clear();
  c.deadF = c.deadV = 0;
  for (int f = c.f0; f < c.f1; f++) {
    if (B.dead(f)) { c.deadF++; continue; }
    for (int k = 0; k < 4; k++) { int v = B.fv[(size_t)f * 4 + k]; if (!c.owns(v)) c.foreign.push_back(v); }
  }
  std::sort(c.foreign.begin(), c.foreign.end());
  c.foreign.erase(std::unique(c.foreign.begin(), c.foreign.end()), c.foreign.end());
  for (int v : c.foreign) if (c.owners.empty() || v >= B.ch[c.owners.back()].v1) c.owners.push_back(B.chunkOf(v));
  for (int v = c.v0; v < c.v1; v++) {
    c.deadV += !B.vn[v];
    for (int k = B.vfo[v]; k < B.ve(v); k++) if (B.vf[k] < c.f0 || B.vf[k] >= c.f1) c.outer.push_back({v, B.vf[k]});
  }
  c.ntri = 2 * (c.f1 - c.f0 - c.deadF);
}
static void countLive(Session &s) {
  Level &B = *s.lv[0];
  int v = 0, f = 0;
  for (auto &c : B.ch) { v += c.v1 - c.v0 - c.deadV; f += c.f1 - c.f0 - c.deadF; }
  B.liveV = v; B.liveF = f;
  s.blV = v; s.blF = f; s.blC = f * 4;
  B.numbered = false;
}
// An undo step may bring back something from before the level got more places.
static void fitPlaces(Session &s) {
  if (s.nl() != 1 || !s.lv[0]->loose) return;
  Level &B = *s.lv[0];
  if (s.grp && s.grp->F.n < (size_t)B.nf) { size_t n = s.grp->F.n; s.grp->F.grow(B.nf); std::fill(s.grp->F.p + n, s.grp->F.p + B.nf, (uint16_t)1); s.gv.lv = nullptr; }
  if (s.hide && s.hide->F.n < (size_t)B.nf) { size_t n = s.hide->F.n; s.hide->F.grow(B.nf); std::memset(s.hide->F.p + n, 0, B.nf - n); }
  if (s.mt && s.mt->P.n < (size_t)B.nv) { size_t n = s.mt->P.n; s.mt->P.grow(B.nv); std::fill(s.mt->P.p + n, s.mt->P.p + B.nv, NOWHERE); }
}

// ---- saving and swapping
static void savePatch(Session &s, Patch::Ch &k, bool mask) {
  Level &B = *s.lv[0];
  Chunk &c = B.ch[k.c];
  auto take = [](auto &to, const auto *from, size_t n) { to.alloc(n); if (n) std::memcpy(to.p, from, to.bytes()); };
  size_t nv = c.v1 - c.v0, nf = c.f1 - c.f0;
  k.r0 = c.r0; k.room = c.room; k.deadF = c.deadF; k.deadV = c.deadV; k.ntri = c.ntri;
  take(k.fv, B.fv.p + (size_t)c.f0 * 4, nf * 4);
  take(k.vfo, B.vfo.p + c.v0, nv); take(k.vn, B.vn.p + c.v0, nv); take(k.vk, B.vk.p + c.v0, nv);
  take(k.vf, B.vf.p + c.r0, c.room);
  take(k.P, B.P.p + c.v0, nv); take(k.was, B.dyn->P.p + c.v0, nv); take(k.cell, B.dyn->cell.p + c.v0, nv);
  if (mask) take(k.M, B.M.p + c.v0, nv);
  if (s.grp) take(k.G, s.grp->F.p + c.f0, nf);
  if (!B.hist.empty() && !B.hist[k.c].empty()) take(k.H, B.hist[k.c].p, nv);
  k.foreign = c.foreign; k.owners = c.owners; k.outer = c.outer;
}
static void swapPatch(Session &s, Patch &p) {
  s.setLevel(0);
  Level &B = *s.lv[0];
  Dyna &D = *B.dyn;
  fitPlaces(s);
  Buf<int> num;
  if (B.mixed) { num = std::move(B.origV); B.mixed = false; }
  std::vector<uint8_t> hit(B.ch.size(), 0);
  B.hist.resize(B.ch.size());
  pfor((int)p.ch.size(), 1, [&](int i) {
    Patch::Ch &k = p.ch[i], now;
    Chunk &c = B.ch[k.c];
    now.c = k.c;
    savePatch(s, now, true);
    auto put = [](auto &from, auto *to) { if (from.n) std::memcpy(to, from.p, from.bytes()); };
    c.r0 = k.r0; c.room = k.room; c.deadF = k.deadF; c.deadV = k.deadV; c.ntri = k.ntri;
    put(k.fv, B.fv.p + (size_t)c.f0 * 4);
    put(k.vfo, B.vfo.p + c.v0); put(k.vn, B.vn.p + c.v0); put(k.vk, B.vk.p + c.v0); put(k.vf, B.vf.p + c.r0);
    put(k.P, B.P.p + c.v0); put(k.was, D.P.p + c.v0); put(k.cell, D.cell.p + c.v0);
    if (k.M.empty()) std::memset(B.M.p + c.v0, 0, sizeof(float) * (c.v1 - c.v0)); else put(k.M, B.M.p + c.v0);
    if (s.grp && !k.G.empty()) put(k.G, s.grp->F.p + c.f0);
    B.hist[k.c] = std::move(k.H);
    c.foreign = std::move(k.foreign); c.owners = std::move(k.owners); c.outer = std::move(k.outer);
    k = std::move(now);
    hit[k.c] = 1;
    B.since[k.c] = B.topo[k.c] = B.moved[k.c] = B.dirtyD[k.c] = 1;
  });
  pfor((int)p.bl.size(), 16, [&](int i) {
    Patch::Bl &k = p.bl[i];
    for (int z = 0; z < 8; z++) std::swap(k.S[z], D.S[(size_t)k.b * 8 + z]);
    if (!k.whole) return;
    std::vector<int> id(D.id.p + D.start[k.b], D.id.p + D.start[k.b] + D.cnt[k.b]);
    std::swap(k.start, D.start[k.b]); std::swap(k.cnt, D.cnt[k.b]); std::swap(k.room, D.room[k.b]);
    std::copy(k.id.begin(), k.id.end(), D.id.p + D.start[k.b]);
    k.id = std::move(id);
    std::swap_ranges(k.first.p, k.first.p + 512, D.first.p + (size_t)k.b * 512);
  });
  for (auto &t : p.top) std::swap(t.to, D.top[((size_t)(t.p[2] - D.o[2]) * D.n[1] + (t.p[1] - D.o[1])) * D.n[0] + (t.p[0] - D.o[0])]);
  std::swap(s.id, p.id);
  countLive(s);
  if (!p.num.empty()) {
    B.number();
    pcopy(B.origV.p, p.num.p, p.num.bytes());  // later places are empty
    B.mixed = true;
  }
  p.num = std::move(num);
  if (s.grp && s.gv.src == s.grp) for (auto &k : p.ch) s.gv.repaint(k.c);
  B.surfaceChanged(hit, true);
  s.version++;
}

// ---- back to a level without empty places, with the same numbers for Blender
static std::unique_ptr<Session> packed(Session &s, bool lattice) {
  Level &B = *s.lv[0];
  B.number();
  auto t = std::make_unique<Session>();
  t->lv.push_back(std::make_shared<Level>());
  Level &X = *t->lv[0];
  X.roomy = lattice;
  const int nv = B.liveV, nf = B.liveF;
  X.nf = nf; X.nc = nf * 4;
  X.fv.alloc(X.nc, X.more(X.nc));
  X.origF.alloc(nf, X.more(nf)); X.origC.alloc(X.nc, X.more(X.nc)); X.origV.alloc(nv, X.more(nv));
  pblocks(B.nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t f = a; f < b; f++) if (int o = B.origF[f]; o >= 0) for (int k = 0; k < 4; k++) X.fv[(size_t)o * 4 + k] = B.origV[B.fv[f * 4 + k]];
  });
  pblocks(nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) { X.origF[f] = (int)f; for (int k = 0; k < 4; k++) X.origC[f * 4 + k] = (int)f * 4 + k; } });
  Buf<int> m = X.renumber(nv);
  finishBase(*t);
  X.P.alloc(nv, X.more(nv)); X.D.alloc(nv, X.more(nv)); X.M.alloc(nv, X.more(nv));
  pblocks(B.nv, 65536, [&](int64_t a, int64_t b) {
    for (int64_t v = a; v < b; v++) if (int o = B.origV[v]; o >= 0) { int w = m[o]; X.P[w] = B.P[v]; X.M[w] = B.M[v]; X.origV[w] = o; }
  });
  X.mixed = true;
  X.allNormals();
  if (!B.hist.empty()) {
    Buf<uint32_t> h;
    h.zalloc(nv);
    pfor((int)B.ch.size(), 1, [&](int c) { if (!B.hist[c].empty()) for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) if (int o = B.origV[v]; o >= 0) h[m[o]] = B.hist[c][v - B.ch[c].v0]; });
    X.setHist(h);
  }
  X.edgeLen = B.edgeLen;
  std::fill(X.dirtyD.begin(), X.dirtyD.end(), 1);
  if (s.grp) {
    t->grp = std::make_shared<Groups>();
    t->grp->F.alloc(nf, X.more(nf));
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) if (int o = B.origF[f]; o >= 0) t->grp->F[o] = s.grp->F[f]; });
  }
  if (lattice) {
    const Dyna &O = *B.dyn;
    auto d = std::make_shared<Dyna>();
    Dyna &D = *d;
    D.res = O.res; D.gap = O.gap; D.h = O.h;
    std::copy(O.o, O.o + 3, D.o); std::copy(O.n, O.n + 3, D.n);
    std::vector<std::pair<uint64_t, int>> l;
    for (int b = 0; b < O.nb; b++) {
      size_t i = O.at[b];
      if (O.top[i] != b) continue;
      uint64_t x = i % O.n[0], y = i / O.n[0] % O.n[1], z = i / O.n[0] / O.n[1], k = 0;
      for (int q = 0; q < 10; q++) k |= (x >> q & 1) << (3 * q) | (y >> q & 1) << (3 * q + 1) | (z >> q & 1) << (3 * q + 2);
      l.push_back({k, b});
    }
    if (!std::is_sorted(l.begin(), l.end())) std::sort(l.begin(), l.end());
    const int nb = (int)l.size();
    D.top.alloc(O.top.n);
    pblocks((int64_t)O.top.n, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) D.top[i] = std::min(O.top[i], -1); });
    D.S.alloc((size_t)nb * 8, nb + 32768); D.first.alloc((size_t)nb * 512, (size_t)nb * 64 + 2097152); D.base.alloc(nb + 1); D.id.alloc(nv, X.more(nv));
    D.base[0] = 0;
    for (int b = 0; b < nb; b++) D.base[b + 1] = D.base[b] + O.cnt[l[b].second];
    pfor(nb, 64, [&](int b) {
      int o = l[b].second;
      D.top[O.at[o]] = b;
      std::memcpy(D.S.p + (size_t)b * 8, O.S.p + (size_t)o * 8, 64);
      std::memcpy(D.first.p + (size_t)b * 512, O.first.p + (size_t)o * 512, 1024);
      for (int k = 0; k < O.cnt[o]; k++) D.id[D.base[b] + k] = m[B.origV[O.id[O.start[o] + k]]];
    });
    D.P.alloc(nv, X.more(nv));
    pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) if (int o = B.origV[v]; o >= 0) D.P[m[o]] = O.P[v]; });
    X.dyn = d;
    enliven(X);
    if (std::any_of(B.since.begin(), B.since.end(), [](uint8_t x) { return x != 0; })) std::fill(X.since.begin(), X.since.end(), 1);
  }
  t->encodeDirty(0);
  t->blV = nv; t->blF = nf; t->blC = nf * 4;
  t->id = s.id;
  t->nextUid = s.nextUid;
  return t;
}
// Undone together with the step before it, which is the state it belongs to.
static void pack(Session &s) {
  if (s.active || s.nl() != 1 || !s.lv[0]->loose) return;
  if (s.hide || s.mt || !s.ls.layers.empty()) {  // these came with an undo step from before the first patch
    const Level &B = *s.lv[0];
    if (B.liveV == B.nv && B.liveF == B.nf) return;
  }
  auto t = packed(s, true);
  if (s.hide) {
    t->hide = std::make_shared<Hide>();
    t->hide->F.alloc(s.lv[0]->liveF);
    for (int f = 0; f < s.lv[0]->nf; f++) if (int o = s.lv[0]->origF[f]; o >= 0) t->hide->F[o] = s.hide->F[f];
  }
  int64_t id = s.state(), was = s.serial;
  Undo u;
  u.kind = Undo::STACK;
  u.chain = !s.undo.empty();
  u.stack = std::make_shared<Stack>(std::move(static_cast<Stack &>(*t)));
  std::swap(static_cast<Stack &>(s), *u.stack);
  s.push(std::move(u));
  if (!s.undo.empty()) s.undo.back().id = id;
  s.serial = was;
}

struct Patcher : Remesher {
  Dyna &D;
  bool grown = false;
  Patcher(Session &s, const CellTable &t) : Remesher(s, t), D(*B.dyn) {
    d = B.dyn;
    h = D.h;
    inv = 1 / h;
    touch = h * TOUCH;
    nt = B.nf * 2;
  }
  ~Patcher() {
    for (int b : lb) D.loc[b] = -1;
    for (int b : fb) D.loc2[b] = -1;
    for (int p : places) D.seen[p] = 0;
    pblocks((int64_t)flagged.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) D.flag[flagged[i]] = 0; });
    for (int v : removed) D.flag[v] = 0;
    for (int v : border) D.flag[v] = 0;
    if (!done) { for (auto &t : flips) D.top[t.first] = t.second; for (auto &t : added) D.top[t.first] = t.second; }
  }
  enum : uint8_t { MOVED = 1, REMOVED = 2, BORDER = 4 };
  bool done = false;
  std::vector<int> flagged, removed, border;
  std::vector<int> places;                     // places near what moved
  std::vector<std::pair<int, int>> added;      // new blocks: their place, and what was there
  std::vector<std::pair<int, int>> flips;      // places without a block that changed sides: what they were

  // Blocks that may change, with their points as they will be, and those that change (as Remesher::Q).
  using Bits = std::array<uint64_t, 8>;
  std::vector<int> lb;
  std::vector<Bits> LS, LQ;
  int touchBlock(int b) {
    int &l = D.loc[b];
    if (l >= 0) return l;
    l = (int)lb.size();
    lb.push_back(b);
    LS.emplace_back();
    std::memcpy(LS.back().data(), D.S.p + (size_t)b * 8, 64);
    LQ.push_back(Bits{});
    return l;
  }
  const uint64_t *points(int b) const { int l = D.loc[b]; return l >= 0 ? LS[l].data() : D.S.p + (size_t)b * 8; }
  const uint64_t *changes(int b) const { static const uint64_t none[8] = {}; int l = D.loc[b]; return l >= 0 ? LQ[l].data() : none; }
  // As Remesher::gather.
  template <class W> void cells(int b, uint8_t *c, W &&w) const {
    int p = D.at[b], bx = p % D.n[0], by = p / D.n[0] % D.n[1], bz = p / D.n[0] / D.n[1];
    const uint64_t *q[8];
    static const uint64_t none[8] = {}, full[8] = {~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull};
    for (int k = 0; k < 8; k++) {
      int x = bx + (k & 1), y = by + (k >> 1 & 1), z = bz + (k >> 2);
      q[k] = none;
      if (x >= D.n[0] || y >= D.n[1] || z >= D.n[2]) continue;
      int i = D.top[place(x, y, z)];
      q[k] = i >= 0 ? w(i) : i == -2 && !ofChanges ? full : none;
    }
    expand(q, c);
  }
  bool ofChanges = false;
  static void expand(const uint64_t *const q[8], uint8_t *c) {
    uint32_t row[9][9], any = 0, all = 511;
    for (int z = 0; z < 9; z++)
      for (int y = 0; y < 9; y++) {
        int k = (z >> 3) * 4 + (y >> 3) * 2, sh = (y & 7) * 8;
        uint32_t r = (uint32_t)(q[k][z & 7] >> sh & 255) | (uint32_t)(q[k + 1][z & 7] >> sh & 1) << 8;
        row[z][y] = r;
        any |= r;
        all &= r;
      }
    if (!any) { std::memset(c, 0, 512); return; }
    if (all == 511) { std::memset(c, 255, 512); return; }
    for (int z = 0; z < 8; z++)
      for (int y = 0; y < 8; y++) {
        uint32_t r0 = row[z][y], r1 = row[z][y + 1], r2 = row[z + 1][y], r3 = row[z + 1][y + 1];
        for (int x = 0; x < 8; x++, c++)
          *c = (uint8_t)((r0 >> x & 3) | (r1 >> x & 3) << 2 | (r2 >> x & 3) << 4 | (r3 >> x & 3) << 6);
      }
  }
  bool at3x(int b, int x, int y, int z, int &i, int &c) const {  // as cellAt
    i = -1;
    int p = D.at[b], bx = p % D.n[0] + (x >> 3), by = p / D.n[0] % D.n[1] + (y >> 3), bz = p / D.n[0] / D.n[1] + (z >> 3);
    if (bx < 0 || by < 0 || bz < 0 || bx >= D.n[0] || by >= D.n[1] || bz >= D.n[2]) return false;
    i = D.top[place(bx, by, bz)];
    c = (z & 7) * 64 + (y & 7) * 8 + (x & 7);
    return i >= 0;
  }
  // The blocks within a step of the listed ones, in the order of space.
  std::vector<int> around(const std::vector<int> &l, bool below) {
    std::vector<int> r;
    std::vector<int> &mark = r;
    for (int b : l) {
      int p = D.at[b], x = p % D.n[0], y = p / D.n[0] % D.n[1], z = p / D.n[0] / D.n[1];
      for (int e = 0; e < 27; e++) {
        int i = x + e % 3 - 1, j = y + e / 3 % 3 - 1, k = z + e / 9 - 1;
        if (below && (i > x || j > y || k > z)) continue;
        if (i < 0 || j < 0 || k < 0 || i >= D.n[0] || j >= D.n[1] || k >= D.n[2]) continue;
        int q = D.top[place(i, j, k)];
        if (q < 0 || D.loc2[q] == -2) continue;
        D.loc2[q] = -2;
        mark.push_back(q);
      }
    }
    for (int b : r) D.loc2[b] = -1;
    std::vector<std::pair<uint64_t, int>> o(r.size());
    for (size_t i = 0; i < r.size(); i++) o[i] = {order(D.at[r[i]]), r[i]};
    std::sort(o.begin(), o.end());
    for (size_t i = 0; i < r.size(); i++) r[i] = o[i].second;
    return r;
  }

  // ---- what moved
  std::vector<std::vector<int>> faces;  // per chunk: those with a vertex that moved
  std::vector<int> fch;                 // the chunks that have some
  bool findMoves() {
    const int n = (int)B.ch.size();
    std::vector<int> cs;
    for (int c = 0; c < n; c++) if (B.since[c]) cs.push_back(c);
    std::vector<std::vector<int>> mv(cs.size());
    const float e = h * 1e-4f;
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      for (int v = k.v0; v < k.v1; v++) {
        if (!B.vn[v]) continue;
        V3 q = B.P[v] - D.P[v];
        if (std::fabs(q.x) <= e && std::fabs(q.y) <= e && std::fabs(q.z) <= e) continue;
        D.flag[v] = MOVED;
        mv[i].push_back(v);
      }
    });
    std::vector<uint8_t> hit(n, 0);
    for (size_t i = 0; i < cs.size(); i++) if (!mv[i].empty()) { hit[cs[i]] = 1; flagged.insert(flagged.end(), mv[i].begin(), mv[i].end()); }
    if (flagged.empty()) return false;
    hit = B.withUsers(hit);
    for (int c = 0; c < n; c++) if (hit[c]) fch.push_back(c);
    faces.resize(fch.size());
    pfor((int)fch.size(), 1, [&](int i) {
      Chunk &k = B.ch[fch[i]];
      for (int f = k.f0; f < k.f1; f++) {
        const int *q = B.fv.p + (size_t)f * 4;
        if (((D.flag[q[0]] | D.flag[q[1]] | D.flag[q[2]] | D.flag[q[3]]) & MOVED) && q[0] != q[1]) faces[i].push_back(f);
      }
    });
    return true;
  }
  // Calls f(triangle in lattice steps) for the triangles of the faces that moved, where they were and where they are.
  template <class F> void eachMovedTri(F &&f) const {
    pfor((int)faces.size(), 1, [&](int i) {
      for (const V3 *P : {(const V3 *)D.P.p, (const V3 *)B.P.p})
        for (int q : faces[i]) for (int t = q * 2; t < q * 2 + 2; t++) { int v[3]; corners0(P, t, v); f(grid(P[v[0]]), grid(P[v[1]]), grid(P[v[2]]), P == B.P.p); }
    });
  }
  // False when the sculpt would get too large for the lattice.
  bool fitGrid() {
    V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
    if (op == UNION) for (V3 p : toolP) {
      lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)};
      hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)};
    }
    for (int v : flagged) for (V3 p : {B.P[v], D.P[v]}) {
      if (!std::isfinite(p.x) || !std::isfinite(p.y) || !std::isfinite(p.z)) return false;
      lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)};
      hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)};
    }
    int o[3], n[3];
    double all = 1;
    bool fits = true;
    for (int room = 1; room >= 0; room--) {  // with room to grow further, if there can be
      all = 1;
      for (int k = 0; k < 3; k++) {
        double a = std::floor(((double)(&lo.x)[k] * inv - 5) / 8), b = std::floor(((double)(&hi.x)[k] * inv + 5) / 8) + 1;
        if (!(std::fabs(a) < 1e6 && std::fabs(b) < 1e6)) return false;
        int e = D.o[k] + D.n[k], more = room ? std::max(2, D.n[k] / 8) : 2;
        o[k] = a < D.o[k] ? (int)a - more : D.o[k];
        n[k] = (b > e ? (int)b + more : e) - o[k];
        fits = fits && o[k] == D.o[k] && n[k] == D.n[k];
        all *= n[k];
      }
      if (fits) return true;
      if (all <= 1.8e8 && std::max({n[0], n[1], n[2]}) <= 1000) break;
      if (!room) return false;
      fits = true;
    }
    Buf<int> top((size_t)all);
    pfor(n[2], 1, [&](int z) {
      for (int y = 0; y < n[1]; y++) {
        int *to = top.p + ((size_t)z * n[1] + y) * n[0], oy = y + o[1] - D.o[1], oz = z + o[2] - D.o[2];
        std::fill(to, to + n[0], -1);
        if (oy >= 0 && oz >= 0 && oy < D.n[1] && oz < D.n[2]) std::memcpy(to + D.o[0] - o[0], D.top.p + place(0, oy, oz), (size_t)D.n[0] * 4);
      }
    });
    pfor(D.nb, 1024, [&](int b) {
      int p = D.at[b], x = p % D.n[0] + D.o[0] - o[0], y = p / D.n[0] % D.n[1] + D.o[1] - o[1], z = p / D.n[0] / D.n[1] + D.o[2] - o[2];
      D.at[b] = (int)(((size_t)z * n[1] + y) * n[0] + x);
    });
    std::copy(o, o + 3, D.o); std::copy(n, n + 3, D.n);
    D.top = std::move(top);
    D.seen.zalloc(D.top.n);
    return true;
  }
  void addBlock(int p) { addBlocks(&p, 1); }
  void addBlocks(const int *ps, size_t n) {
    const int b0 = D.nb;
    D.nb += (int)n;
    D.S.grow((size_t)D.nb * 8); D.first.grow((size_t)D.nb * 512);
    for (Buf<int> *q : {&D.at, &D.start, &D.cnt, &D.room, &D.loc, &D.loc2}) q->grow(D.nb);
    std::unordered_map<int, int> was;  // of places that changed sides before: they go back to that
    for (auto &t : flips) was.insert(t);
    for (size_t i = 0; i < n; i++) { auto f = was.find(ps[i]); added.push_back({ps[i], f == was.end() ? D.top[ps[i]] : f->second}); if (f != was.end()) f->second = 0; }
    if (!was.empty()) std::erase_if(flips, [&](auto &t) { return was[t.first] == 0; });
    pblocks((int64_t)n, 512, [&](int64_t x, int64_t y) {
      for (int64_t i = x; i < y; i++) {
        const int b = b0 + (int)i, p = ps[i];
        std::memset(D.S.p + (size_t)b * 8, D.top[p] == -2 ? 255 : 0, 64);
        std::memset(D.first.p + (size_t)b * 512, 0, 1024);
        D.at[b] = p;
        D.start[b] = D.idEnd; D.cnt[b] = D.room[b] = 0;
        D.loc[b] = D.loc2[b] = -1;
        D.top[p] = b;
      }
    });
  }

  // ---- which points of the lattice change
  std::vector<uint8_t> col;
  void mark() {
    std::mutex m;
    auto mine = [&](V3 a, V3 b, V3 c, auto &&f) { blocksAt(a, b, c, MARGIN, f); };
    pfor((int)faces.size(), 1, [&](int i) {
      std::vector<int> l;
      for (const V3 *P : {(const V3 *)D.P.p, (const V3 *)B.P.p})
        for (int q : faces[i]) for (int t = q * 2; t < q * 2 + 2; t++) {
          int v[3];
          corners0(P, t, v);
          mine(grid(P[v[0]]), grid(P[v[1]]), grid(P[v[2]]), [&](size_t p) { if (!D.seen[p] && !_InterlockedExchange8((char *)&D.seen[p], 1)) l.push_back((int)p); });
        }
      std::lock_guard<std::mutex> k(m);
      places.insert(places.end(), l.begin(), l.end());
    });
    std::sort(places.begin(), places.end());  // the same result every time
    for (int p : places) if (D.top[p] < 0) addBlock(p);
    lb.reserve(places.size() * 2); LS.reserve(places.size() * 2); LQ.reserve(places.size() * 2);
    for (int p : places) touchBlock(D.top[p]);
    for (int v : flagged) touchBlock(D.cell[v] >> 9);
    col.assign((size_t)D.n[0] * D.n[1], 0);
    eachMovedTri([&](V3 a, V3 b, V3 c, bool) {
      int x0 = std::max(0, (int)std::floor((std::min(a.x, std::min(b.x, c.x)) - 1) * 0.125f)), x1 = std::min(D.n[0] - 1, (int)std::floor((std::max(a.x, std::max(b.x, c.x)) + 1) * 0.125f));
      int y0 = std::max(0, (int)std::floor((std::min(a.y, std::min(b.y, c.y)) - 1) * 0.125f)), y1 = std::min(D.n[1] - 1, (int)std::floor((std::max(a.y, std::max(b.y, c.y)) + 1) * 0.125f));
      for (int y = y0; y <= y1; y++) for (int x = x0; x <= x1; x++) Remesher::mark(col[(size_t)y * D.n[0] + x]);
      blocksAt(a, b, c, 1, [&](size_t p) {
        int i = D.top[p], lo[3], hi[3], o[3] = {(int)(p % D.n[0]) * 8, (int)(p / D.n[0] % D.n[1]) * 8, (int)(p / D.n[0] / D.n[1]) * 8};
        if (i < 0 || D.loc[i] < 0) return;
        for (int k = 0; k < 3; k++) {
          float x = (&a.x)[k], y = (&b.x)[k], z = (&c.x)[k];
          lo[k] = std::max(0, (int)std::floor(std::min(x, std::min(y, z))) - 1 - o[k]);
          hi[k] = std::min(7, (int)std::ceil(std::max(x, std::max(y, z))) + 1 - o[k]);
        }
        if (lo[0] > hi[0] || lo[1] > hi[1] || lo[2] > hi[2]) return;
        uint64_t row = ((1ull << (hi[0] - lo[0] + 1)) - 1) << lo[0], w = 0;
        for (int y = lo[1]; y <= hi[1]; y++) w |= row << (8 * y);
        for (int z = lo[2]; z <= hi[2]; z++) {
          uint64_t &q = LQ[D.loc[i]][z];
          if ((q & w) != w) _InterlockedOr64((long long *)&q, (long long)w);
        }
      });
    });
    for (int v : flagged) { uint32_t c = D.cell[v]; LQ[D.loc[c >> 9]][c >> 6 & 7] |= 1ull << (c & 63); }
    for (size_t i = 0; i < lb.size(); i++) {
      uint64_t any = 0;
      for (uint64_t x : LQ[i]) any |= x;
      if (any) col[D.at[lb[i]] % col.size()] = 1;
    }
  }
  // Which points the surface winds around, before and now, along the rays that may have changed. See Remesher::winding.
  bool wind() {
    const int nz = D.n[2];
    std::vector<int> cols;
    std::vector<int> num(col.size(), -1);
    for (size_t i = 0; i < col.size(); i++) if (col[i]) { num[i] = (int)cols.size(); cols.push_back((int)i); }
    Buf<int> slot((size_t)cols.size() * nz);
    std::vector<int> first(cols.size() + 1, 0);
    pfor((int)cols.size(), 16, [&](int i) { int n = 0; for (int z = 0; z < nz; z++) { int b = D.top[(size_t)z * col.size() + cols[i]]; slot[(size_t)i * nz + z] = b >= 0 ? n++ : b; } first[i + 1] = n; });
    for (size_t i = 0; i < cols.size(); i++) first[i + 1] += first[i];
    Buf<int8_t> step[2];
    for (auto &x : step) { x.alloc((size_t)first.back() * 512); pcopyZero(x.p, x.bytes()); }
    std::atomic<bool> out{false};
    auto count = [&](V3 a, V3 b, V3 c, bool was, bool is) {
      constexpr int64_t ONE = (int64_t)FINE * 2;
      auto fix = [](float x) { return (int64_t)std::floor((double)x * FINE) * 2 + 1; };
      int64_t ax = fix(a.x), ay = fix(a.y), bx = fix(b.x), by = fix(b.y), cx = fix(c.x), cy = fix(c.y);
      int x0 = (int)(std::min(ax, std::min(bx, cx)) / ONE) + 1, x1 = (int)(std::max(ax, std::max(bx, cx)) / ONE);
      int y0 = (int)(std::min(ay, std::min(by, cy)) / ONE) + 1, y1 = (int)(std::max(ay, std::max(by, cy)) / ONE);
      if (x0 > x1 || y0 > y1) return;
      int64_t A = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
      if (!A) return;
      int8_t w = A > 0 ? -1 : 1;
      if (A < 0) { std::swap(bx, cx); std::swap(by, cy); std::swap(b.z, c.z); A = -A; }
      auto side = [](int64_t px, int64_t py, int64_t qx, int64_t qy, int64_t x, int64_t y, int64_t &e) {
        int64_t dx = qx - px, dy = qy - py;
        e = dx * (y - py) - dy * (x - px);
        return e > 0 || (e == 0 && (dy > 0 || (dy == 0 && dx < 0)));
      };
      for (int y = y0; y <= y1; y++)
        for (int x = x0; x <= x1; x++) {
          int i = num[(size_t)(y >> 3) * D.n[0] + (x >> 3)];
          if (i < 0) continue;
          int64_t u, v, t;
          if (!side(bx, by, cx, cy, x * ONE, y * ONE, u) || !side(cx, cy, ax, ay, x * ONE, y * ONE, v) || !side(ax, ay, bx, by, x * ONE, y * ONE, t)) continue;
          double z = ((double)u * a.z + (double)v * b.z + (double)t * c.z) / (double)A;
          int k = std::max(0, (int)std::ceil(z)), j = (k >> 3) < nz ? slot[(size_t)i * nz + (k >> 3)] : -1;
          if (j < 0) { out = true; continue; }
          size_t q = (size_t)(first[i] + j) * 512 + (k & 7) * 64 + (y & 7) * 8 + (x & 7);
          if (was) _InterlockedExchangeAdd8((char *)&step[0][q], w);
          if (is) _InterlockedExchangeAdd8((char *)&step[1][q], w);
        }
    };
    // Sums over the columns, to see quickly whether a chunk or face is over one of them.
    const int w = D.n[0] + 1;
    std::vector<int> sum((size_t)w * (D.n[1] + 1), 0);
    for (int y = 0; y < D.n[1]; y++) for (int x = 0; x < D.n[0]; x++) sum[(size_t)(y + 1) * w + x + 1] = sum[(size_t)(y + 1) * w + x] + sum[(size_t)y * w + x + 1] - sum[(size_t)y * w + x] + (col[(size_t)y * D.n[0] + x] != 0);
    auto over = [&](float ax, float ay, float bx, float by) {
      int x0 = std::clamp((int)std::floor(ax * 0.125f), 0, D.n[0]), y0 = std::clamp((int)std::floor(ay * 0.125f), 0, D.n[1]);
      int x1 = std::clamp((int)std::floor(bx * 0.125f) + 1, 0, D.n[0]), y1 = std::clamp((int)std::floor(by * 0.125f) + 1, 0, D.n[1]);
      return x0 < x1 && y0 < y1 && sum[(size_t)y1 * w + x1] - sum[(size_t)y0 * w + x1] - sum[(size_t)y1 * w + x0] + sum[(size_t)y0 * w + x0] > 0;
    };
    std::vector<int> cs;
    for (int c = 0; c < (int)B.ch.size(); c++) {
      if (B.ch[c].deadF == B.ch[c].f1 - B.ch[c].f0) continue;
      V3 a = grid(B.ch[c].lo), b = grid(B.ch[c].hi);
      if (over(a.x, a.y, b.x, b.y)) cs.push_back(c);
    }
    const V3 off = grid({0, 0, 0});
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      const __m128 I = _mm_set1_ps(inv), O = set3(off);
      for (int f = k.f0; f < k.f1; f++) {
        const int *q = B.fv.p + (size_t)f * 4;
        if (q[0] == q[1]) continue;
        __m128 p0 = load3(B.P[q[0]]), p1 = load3(B.P[q[1]]), p2 = load3(B.P[q[2]]), p3 = load3(B.P[q[3]]);
        V3 a = get3(_mm_add_ps(_mm_mul_ps(_mm_min_ps(_mm_min_ps(p0, p1), _mm_min_ps(p2, p3)), I), O));
        V3 b = get3(_mm_add_ps(_mm_mul_ps(_mm_max_ps(_mm_max_ps(p0, p1), _mm_max_ps(p2, p3)), I), O));
        if (!over(a.x, a.y, b.x, b.y)) continue;
        bool moved = ((D.flag[q[0]] | D.flag[q[1]] | D.flag[q[2]] | D.flag[q[3]]) & MOVED) != 0;
        for (int t = f * 2; t < f * 2 + 2; t++) { int v[3]; corners0(B.P.p, t, v); count(grid(B.P[v[0]]), grid(B.P[v[1]]), grid(B.P[v[2]]), !moved, true); }
      }
    });
    pfor((int)faces.size(), 1, [&](int i) {
      for (int f : faces[i]) for (int t = f * 2; t < f * 2 + 2; t++) { int v[3]; corners0(D.P.p, t, v); count(grid(D.P[v[0]]), grid(D.P[v[1]]), grid(D.P[v[2]]), true, false); }
    });
    if (out) return false;
    std::mutex m;
    struct Point { int b, z; uint64_t f, x; };  // what is inside now, and what changed
    std::vector<Point> more;
    pfor((int)cols.size(), 4, [&](int i) {
      __m256i lo[2], hi[2], zero = _mm256_setzero_si256();
      lo[0] = lo[1] = hi[0] = hi[1] = zero;
      auto bits = [&](int k) { return (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(lo[k], zero)) | (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(hi[k], zero)) << 32; };
      std::vector<Point> l;
      std::vector<std::pair<int, int>> fl;
      for (int z = 0; z < nz; z++) {
        int j = slot[(size_t)i * nz + z];
        if (j < 0) {
          bool was = bits(0) == ~0ull, is = bits(1) == ~0ull;
          if (was != is && is != (j == -2)) fl.push_back({(int)((size_t)z * col.size() + cols[i]), is ? -2 : -1});
          continue;
        }
        int b = D.top[(size_t)z * col.size() + cols[i]], at = D.loc[b];
        for (int k = 0; k < 8; k++) {
          for (int e = 0; e < 2; e++) {
            const int8_t *q = step[e].p + (size_t)(first[i] + j) * 512 + k * 64;
            lo[e] = _mm256_adds_epi8(lo[e], _mm256_loadu_si256((const __m256i *)q));
            hi[e] = _mm256_adds_epi8(hi[e], _mm256_loadu_si256((const __m256i *)(q + 32)));
          }
          uint64_t f0 = bits(0), f = bits(1), use = f ^ f0;
          if (at >= 0) {
            uint64_t &S = LS[at][k], &q = LQ[at][k];
            use |= q;
            uint64_t to = (S & ~use) | (f & use);
            q |= to ^ S;
            S = to;
          } else if (use) l.push_back({b, k, f, use});
        }
      }
      for (int k = 0; k < 2; k++) if (!_mm256_testz_si256(lo[k], lo[k]) || !_mm256_testz_si256(hi[k], hi[k])) out = true;
      if (l.empty() && fl.empty()) return;
      std::lock_guard<std::mutex> g(m);
      more.insert(more.end(), l.begin(), l.end());
      flips.insert(flips.end(), fl.begin(), fl.end());
    });
    for (auto &t : flips) std::swap(D.top[t.first], t.second);
    for (auto &p : more) {
      int l = touchBlock(p.b);
      uint64_t &S = LS[l][p.z], to = (S & ~p.x) | (p.f & p.x);
      LQ[l][p.z] |= to ^ S;
      S = to;
    }
    return !out;
  }
  static void pcopyZero(void *p, size_t n) { pblocks((int64_t)n, 1 << 18, [&](int64_t a, int64_t b) { std::memset((char *)p + a, 0, b - a); }); }
  std::vector<int> changedBlocks() const {
    std::vector<int> r;
    for (size_t i = 0; i < lb.size(); i++) { uint64_t any = 0; for (uint64_t x : LQ[i]) any |= x; if (any) r.push_back(lb[i]); }
    return r;
  }
  void set(int b, int c, bool on) {
    int l = touchBlock(b);
    uint64_t bit = 1ull << (c & 63), &x = LS[l][c >> 6];
    if (on) x |= bit; else x &= ~bit;
    LQ[l][c >> 6] |= bit;
  }
  // As Remesher::dropSpecks.
  void specks() {
    constexpr int MOST = 20;
    std::vector<int> l = around(changedBlocks(), false);
    std::mutex m;
    std::vector<std::array<int, 3>> flip;
    pfor((int)l.size(), 16, [&](int q0) {
      int b = l[q0];
      const uint64_t *w = points(b);
      uint64_t any = 0, all = ~0ull;
      for (int z = 0; z < 8; z++) { any |= w[z]; all &= w[z]; }
      if (!any || !~all) return;
      for (int in = 1; in >= 0; in--)
        for (int z = 0; z < 8; z++) {
          uint64_t x = in ? w[z] : ~w[z], below = z ? (in ? w[z - 1] : ~w[z - 1]) : 0;
          for (uint64_t k = x & ~(x << 1 & 0xFEFEFEFEFEFEFEFEull) & ~(x << 8) & ~below; k; k &= k - 1) {
            int c = (int)_tzcnt_u64(k), i, j;
            std::array<int, 3> at[MOST + 1] = {{c & 7, c >> 3, z}};
            int n = 1;
            for (int q = 0; q < n && n <= MOST; q++)
              for (int e = 0; e < 27 && n <= MOST; e++) {
                int dx = e % 3 - 1, dy = e / 3 % 3 - 1, dz = e / 9 - 1, far = std::abs(dx) + std::abs(dy) + std::abs(dz);
                if (!far || far > (in ? 2 : 1)) continue;
                std::array<int, 3> g = {at[q][0] + dx, at[q][1] + dy, at[q][2] + dz};
                if (g[0] < -8 || g[1] < -8 || g[2] < -8 || g[0] > 15 || g[1] > 15 || g[2] > 15 || !at3x(b, g[0], g[1], g[2], i, j)) { n = MOST + 1; break; }
                int v = (int)(points(i)[j >> 6] >> (j & 63) & 1);
                if (v == in && std::find(at, at + n, g) == at + n) at[n++] = g;
              }
            if (n > MOST) continue;
            std::lock_guard<std::mutex> g(m);
            for (int q = 0; q < n; q++) { at3x(b, at[q][0], at[q][1], at[q][2], i, j); flip.push_back({i, j, !in}); }
          }
        }
    });
    for (auto &f : flip) set(f[0], f[1], f[2] != 0);
  }

  // Puts places without a block on one side.
  void flipTo(const std::vector<int> &ps, int to) {
    if (ps.empty()) return;
    std::unordered_set<int> was;  // what they were first is known already
    for (auto &t : flips) was.insert(t.first);
    for (int p : ps) { if (!was.count(p)) flips.push_back({p, D.top[p]}); D.top[p] = to; }
  }
  int toolTris() const { return (int)(toolT.size() / 3); }
  // Combines the lattice with the loaded tool. Looks only at what is near the surface of the tool, and at what lies whole on
  // the side of it that changes. Returns whether something does. As Remesher::winding and combine.
  bool much = false;  // so much that doing all is as fast, and nothing was done
  bool join() {
    const int n0 = D.n[0], n1 = D.n[1], n2 = D.n[2], nx = n0 * 8, ny = n1 * 8, nz = n2 * 8;
    const size_t nc = (size_t)n0 * n1;
    Buf<int> num;             // place -> 1 + its number in close
    num.zalloc(D.top.n);
    std::vector<int> close;   // places near the surface of the tool
    std::mutex m;
    pblocks(toolTris(), 8192, [&](int64_t a, int64_t b) {
      std::vector<int> l;
      for (int64_t t = a + own(); t < b + own(); t++) {
        int v[3];
        corners0(base, (int)t, v);
        blocksAt(grid(at3(base, v[0])), grid(at3(base, v[1])), grid(at3(base, v[2])), MARGIN, [&](size_t p) { if (!num[p] && !_InterlockedExchange((long *)&num[p], 1)) l.push_back((int)p); });
      }
      std::lock_guard<std::mutex> k(m);
      close.insert(close.end(), l.begin(), l.end());
    });
    std::sort(close.begin(), close.end());  // the same result every time
    pblocks((int64_t)close.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) num[close[i]] = (int)i + 1; });
    Buf<int8_t> under, step;  // passes below the grid, 64 per column. Passes at each point of the close places
    under.zalloc((size_t)nx * ny);
    step.alloc(close.size() * 512);
    pcopyZero(step.p, step.bytes());
    std::vector<uint8_t> hit(nc, 0);
    const bool turn = toolTurned();
    eachTri(base, nullptr, own(), tris(), [&](int, V3 a, V3 b, V3 c) {
      constexpr int64_t ONE = (int64_t)FINE * 2;
      auto fix = [](float x) { return (int64_t)std::floor((double)x * FINE) * 2 + 1; };
      int64_t ax = fix(a.x), ay = fix(a.y), bx = fix(b.x), by = fix(b.y), cx = fix(c.x), cy = fix(c.y);
      if (std::max(ax, std::max(bx, cx)) < 0 || std::max(ay, std::max(by, cy)) < 0) return;
      int x0 = (int)(std::min(ax, std::min(bx, cx)) / ONE) + 1, x1 = std::min(nx - 1, (int)(std::max(ax, std::max(bx, cx)) / ONE));
      int y0 = (int)(std::min(ay, std::min(by, cy)) / ONE) + 1, y1 = std::min(ny - 1, (int)(std::max(ay, std::max(by, cy)) / ONE));
      if (std::min(ax, std::min(bx, cx)) < 0) x0 = 0;
      if (std::min(ay, std::min(by, cy)) < 0) y0 = 0;
      if (x0 > x1 || y0 > y1) return;
      int64_t A = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
      if (!A) return;
      int8_t w = (A > 0) == turn ? 1 : -1;
      if (A < 0) { std::swap(bx, cx); std::swap(by, cy); std::swap(b.z, c.z); A = -A; }
      auto side = [](int64_t px, int64_t py, int64_t qx, int64_t qy, int64_t x, int64_t y, int64_t &e) {
        int64_t dx = qx - px, dy = qy - py;
        e = dx * (y - py) - dy * (x - px);
        return e > 0 || (e == 0 && (dy > 0 || (dy == 0 && dx < 0)));
      };
      for (int y = y0; y <= y1; y++)
        for (int x = x0; x <= x1; x++) {
          int64_t u, v, t;
          if (!side(bx, by, cx, cy, x * ONE, y * ONE, u) || !side(cx, cy, ax, ay, x * ONE, y * ONE, v) || !side(ax, ay, bx, by, x * ONE, y * ONE, t)) continue;
          double z = ((double)u * a.z + (double)v * b.z + (double)t * c.z) / (double)A;
          int k = std::max(0, (int)std::ceil(z));
          if (k >= nz) continue;
          const size_t q = (size_t)(y >> 3) * n0 + (x >> 3), e = (y & 7) * 8 + (x & 7);
          Remesher::mark(hit[q]);
          if (!k) { _InterlockedExchangeAdd8((char *)&under[q * 64 + e], w); continue; }
          int i = num[place(x >> 3, y >> 3, k >> 3)];
          if (i) _InterlockedExchangeAdd8((char *)&step[(size_t)(i - 1) * 512 + (k & 7) * 64 + e], w);
        }
    });
    std::vector<Bits> in(close.size(), Bits{});  // the tool there
    std::vector<int> whole;                      // the other places that change
    std::atomic<bool> both{false};
    auto some = [&](int p) { int b = D.top[p]; if (b < 0) return b == -2; const uint64_t *S = points(b); uint64_t any = 0; for (int k = 0; k < 8; k++) any |= S[k]; return any != 0; };
    pfor((int)nc, 64, [&](int c) {
      if (!hit[c] && op != INTERSECT) return;
      std::vector<int> l;
      __m256i zero = _mm256_setzero_si256(), lo = _mm256_loadu_si256((const __m256i *)&under[(size_t)c * 64]), hi = _mm256_loadu_si256((const __m256i *)&under[(size_t)c * 64 + 32]);
      auto bits = [&] { return (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(lo, zero)) | (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(hi, zero)) << 32; };
      for (int z = 0; z < n2; z++) {
        const int p = (int)((size_t)z * nc + c), i = num[p] - 1;
        if (i < 0) {
          const bool is = bits() == ~0ull;
          if (is && !both && op != UNION && some(p)) both = true;
          if (is != (op == INTERSECT) && D.top[p] != (op == UNION ? -2 : -1)) l.push_back(p);
          continue;
        }
        for (int k = 0; k < 8; k++) {
          const int8_t *q = step.p + (size_t)i * 512 + k * 64;
          lo = _mm256_adds_epi8(lo, _mm256_loadu_si256((const __m256i *)q));
          hi = _mm256_adds_epi8(hi, _mm256_loadu_si256((const __m256i *)(q + 32)));
          in[i][k] = bits();
        }
      }
      if (l.empty()) return;
      std::lock_guard<std::mutex> g(m);
      whole.insert(whole.end(), l.begin(), l.end());
    });
    step.clear(); under.clear(); num.clear();
    std::sort(whole.begin(), whole.end());
    std::vector<int> add, turned;
    const int solid = op == UNION ? -1 : -2;  // places the surface of the tool runs through, and those that go to the other side
    for (int p : close) if (D.top[p] == solid) add.push_back(p);
    for (int p : whole) if (D.top[p] == solid) turned.push_back(p);
    if (!add.empty()) addBlocks(add.data(), add.size());
    std::vector<uint8_t> use(close.size(), 0);
    pblocks((int64_t)close.size(), 1024, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) {
        const int q = D.top[close[i]];
        if (q < 0) continue;
        const uint64_t *S = points(q);
        uint64_t x = 0, any = 0;
        for (int k = 0; k < 8; k++) {
          const uint64_t t = in[i][k], to = op == UNION ? S[k] | t : op == SUBTRACT ? S[k] & ~t : S[k] & t;
          any |= S[k] & t;
          x |= to ^ S[k];
          in[i][k] = to;
        }
        use[i] = x != 0;
        if (any) both = true;
      }
    });
    if (!both && op != UNION) throw std::runtime_error("the two objects do not overlap");
    int64_t gone = 0;  // vertices in the blocks that change
    for (size_t i = 0; i < close.size(); i++) if (use[i]) gone += D.cnt[D.top[close[i]]];
    for (int p : whole) if (D.top[p] >= 0) gone += D.cnt[D.top[p]];
    if (gone * 5 > (int64_t)B.verts() * 2) { much = true; return true; }
    bool any = !turned.empty();
    auto put = [&](int b, auto &&to) { any = true; int l = touchBlock(b); for (int k = 0; k < 8; k++) { uint64_t t = to(k); LQ[l][k] |= t ^ LS[l][k]; LS[l][k] = t; } };
    for (size_t i = 0; i < close.size(); i++) if (use[i]) put(D.top[close[i]], [&](int k) { return in[i][k]; });
    const uint64_t all = op == UNION ? ~0ull : 0;
    for (int p : whole) {
      const int b = D.top[p];
      if (b < 0) continue;
      const uint64_t *S = points(b);
      if (std::any_of(S, S + 8, [&](uint64_t x) { return x != all; })) put(b, [&](int) { return all; });
    }
    flipTo(turned, op == UNION ? -2 : -1);
    return any;
  }

  // Takes away everything under the path of a brush. Returns whether there was something.
  const Swath *cut = nullptr;
  bool erase() {
    V3 org{(float)D.o[0] * 8, (float)D.o[1] * 8, (float)D.o[2] * 8};
    auto where = [&](float x, float y, float z) { return (org + V3{x + 0.5f, y + 0.5f, z + 0.5f}) * h; };  // of a point of the lattice
    constexpr int C = 8;  // blocks are looked at in groups of this many each way
    const int g[3] = {(D.n[0] + C - 1) / C, (D.n[1] + C - 1) / C, (D.n[2] + C - 1) / C};
    struct Found { std::vector<int> all, some, add, drop; };  // blocks to clear, to look at. Places inside: to make a block of, to clear
    std::vector<Found> found((size_t)g[0] * g[1] * g[2]);
    pfor((int)found.size(), 1, [&](int i) {
      const int c[3] = {i % g[0] * C, i / g[0] % g[1] * C, i / g[0] / g[1] * C};
      V3 m = where(c[0] * 8 + C * 4 - 0.5f, c[1] * 8 + C * 4 - 0.5f, c[2] * 8 + C * 4 - 0.5f);
      const float r = C * 8 * 0.8661f * h, sl = cut->slack(m, r);
      if (sl > 0 && cut->at(m) > (r + 4 * h) * sl) return;
      Found &o = found[i];
      thread_local std::vector<Swath::Seg> sg;
      cut->near(m, r + 10 * h, sg);
      if (sg.empty()) return;
      for (int z = c[2]; z < std::min(c[2] + C, D.n[2]); z++) for (int y = c[1]; y < std::min(c[1] + C, D.n[1]); y++) for (int x = c[0]; x < std::min(c[0] + C, D.n[0]); x++) {
        const int p = (int)place(x, y, z), b = D.top[p];
        if (b == -1) continue;
        if (b >= 0) { const uint64_t *S = points(b); uint64_t any = 0; for (int k = 0; k < 8; k++) any |= S[k]; if (!any) continue; }
        V3 q = where(x * 8 + 3.5f, y * 8 + 3.5f, z * 8 + 3.5f);
        const float e = 9.3f * h, s1 = cut->slack(q, e), f = s1 > 0 ? cut->at(q, nullptr, sg.data(), sg.size()) : 0;
        if (f > e * s1) continue;
        const bool whole = f < -e * s1;
        (b >= 0 ? whole ? o.all : o.some : whole ? o.drop : o.add).push_back(b >= 0 ? b : p);
      }
    });
    std::vector<int> all, some, add, drop;
    for (auto &f : found) { all.insert(all.end(), f.all.begin(), f.all.end()); some.insert(some.end(), f.some.begin(), f.some.end()); add.insert(add.end(), f.add.begin(), f.add.end()); drop.insert(drop.end(), f.drop.begin(), f.drop.end()); }
    std::sort(add.begin(), add.end());
    if (!add.empty()) addBlocks(add.data(), add.size());
    for (int p : add) some.push_back(D.top[p]);
    flipTo(drop, -1);
    std::vector<Bits> gone(some.size());
    pfor((int)some.size(), 16, [&](int i) {
      gone[i] = {};
      const int p = D.at[some[i]], x = p % D.n[0] * 8, y = p / D.n[0] % D.n[1] * 8, z = p / D.n[0] / D.n[1] * 8;
      const uint64_t *S = points(some[i]);
      thread_local std::vector<Swath::Seg> sg;
      cut->near(where(x + 3.5f, y + 3.5f, z + 3.5f), 6.1f * h, sg);
      if (sg.empty()) return;
      for (int k = 0; k < 8; k++) for (int j = 0; j < 8; j++) if (S[k] >> (j * 8) & 255) gone[i][k] |= (uint64_t)cut->inside8(where((float)x, (float)(y + j), (float)(z + k)), h, sg) << (j * 8);
      for (int k = 0; k < 8; k++) gone[i][k] &= S[k];
    });
    bool any = !drop.empty();
    auto clear = [&](int b, const Bits *m) {
      uint64_t x = 0;
      if (m) for (uint64_t k : *m) x |= k;
      if (m && !x) return;
      any = true;
      int l = touchBlock(b);
      for (int k = 0; k < 8; k++) { uint64_t t = m ? (*m)[k] : LS[l][k]; LS[l][k] &= ~t; LQ[l][k] |= t; }
    };
    for (int b : all) clear(b, nullptr);
    for (size_t i = 0; i < some.size(); i++) clear(some[i], &gone[i]);
    return any;
  }
  // Each face stands between two neighboring points of the lattice, one inside and one outside. When they are neighbors along
  // x, this gives the first of them. 1: that, 0: along another axis, -1: the face is something else.
  int alongX(int f, int &b, int &q) const {
    const int *v = B.fv.p + (size_t)f * 4;
    int lo[3], hi[3], top = -1;
    for (int j = 0; j < 4; j++) {
      const int bj = (int)(D.cell[v[j]] / 512), qj = (int)(D.cell[v[j]] % 512), p = D.at[bj];
      const int x[3] = {p % D.n[0] * 8 + (qj & 7), p / D.n[0] % D.n[1] * 8 + (qj >> 3 & 7), p / D.n[0] / D.n[1] * 8 + (qj >> 6)};
      for (int a = 0; a < 3; a++) { if (!j || x[a] < lo[a]) lo[a] = x[a]; if (!j || x[a] > hi[a]) hi[a] = x[a]; }
      if (x[0] + x[1] + x[2] > top) { top = x[0] + x[1] + x[2]; b = bj; q = qj; }
    }
    return lo[0] != hi[0] ? 0 : hi[1] == lo[1] + 1 && hi[2] == lo[2] + 1 ? 1 : -1;
  }
  bool inside(int b, int q) const { return D.S[(size_t)b * 8 + (q >> 6)] >> (q & 63) & 1; }  // before
  // Takes away what the hidden faces enclose, also around a hollow in there that is not hidden, and fills up hidden hollows.
  // False when they are not whole pieces of their own.
  bool drop(const HideView &H) {
    Buf<uint64_t> turn;  // as D.S: the hidden surface runs between this point and the next one along x
    turn.zalloc((size_t)D.nb * 8);
    std::vector<uint8_t> row((size_t)D.n[1] * D.n[2], 0);
    std::atomic<bool> bad{false};
    pfor((int)B.ch.size(), 1, [&](int c) {
      const Chunk &k = B.ch[c];
      if (!H.fs[c] || bad) return;
      for (int f = k.f0; f < k.f1; f++) {
        if (!H.F[f] || B.dead(f)) continue;
        for (int j = 0; j < 4; j++) if (!H.V[B.fv[(size_t)f * 4 + j]]) { bad = true; return; }
        int b, q, r = alongX(f, b, q);
        if (!r) continue;
        if (r < 0) { bad = true; return; }
        _InterlockedXor64((volatile long long *)&turn[(size_t)b * 8 + (q >> 6)], 1ll << (q & 63));
        std::atomic_ref<uint8_t>(row[D.at[b] / D.n[0]]).store(1, std::memory_order_relaxed);
      }
    });
    if (bad) return false;
    struct Got { std::vector<std::pair<int, Bits>> in; std::vector<int> all; };
    std::vector<Got> got(row.size());
    pfor((int)row.size(), 4, [&](int r) {
      if (!row[r] || bad) return;
      int8_t in[64] = {};  // per row of points: in how many hidden pieces, less the hidden hollows
      auto same = [&](int8_t x) { return std::all_of(in, in + 64, [&](int8_t y) { return y == x; }); };
      for (int x = 0; x < D.n[0]; x++) {
        const int p = r * D.n[0] + x, b = D.top[p];
        if (b < 0) {
          if (same(0)) continue;
          const bool some = b == -2 ? std::any_of(in, in + 64, [](int8_t y) { return y > 0; }) : std::any_of(in, in + 64, [](int8_t y) { return y < 0; });
          if (!some) continue;
          if (!std::all_of(in, in + 64, [&](int8_t y) { return b == -2 ? y > 0 : y < 0; })) { bad = true; return; }
          got[r].all.push_back(p);
          continue;
        }
        const uint64_t *S = D.S.p + (size_t)b * 8, *t = turn.p + (size_t)b * 8;
        Bits m{};  // changes
        uint64_t any = 0;
        for (int k = 0; k < 64; k++) {
          const int z = k >> 3, sh = (k & 7) * 8;
          const uint32_t tk = t[z] >> sh & 255, sk = S[z] >> sh & 255;
          uint32_t out = 0;
          if (!tk) out = in[k] > 0 ? sk : in[k] < 0 ? ~sk & 255 : 0;
          else for (int i = 0; i < 8; i++) {
            const bool is = sk >> i & 1;
            if (in[k] > 0 ? is : in[k] < 0 && !is) out |= 1u << i;
            if (tk >> i & 1) in[k] += is ? -1 : 1;
          }
          m[z] |= (uint64_t)out << sh;
          any |= out;
        }
        if (any) got[r].in.push_back({b, m});
      }
      if (!same(0)) bad = true;
    });
    if (bad) return false;
    for (auto &g : got) {
      for (int p : g.all) { flips.push_back({p, D.top[p]}); D.top[p] = -3 - D.top[p]; }
      for (auto &[b, m] : g.in) { int l = touchBlock(b); for (int z = 0; z < 8; z++) { LS[l][z] ^= m[z]; LQ[l][z] |= m[z]; } }
    }
    return true;
  }
  // After findPlaces(): what is kept has to come out as it was. Only cells that both have something in are made anew, and
  // their vertices take the place and the data of the old ones. The rest of what goes has to be hollows. False when not.
  bool keepRest(const HideView &H) {
    std::unordered_map<uint32_t, std::vector<int>> old;
    int64_t hidden = 0;
    for (int v : removed) if (H.V[v]) hidden++; else old[D.cell[v]].push_back(v);
    int64_t all = 0;
    for (auto &k : B.ch) for (int v = k.v0; v < k.v1; v++) all += H.V[v] && !B.gone(v);
    if (hidden != all) return false;
    was.resize(nw.size());
    for (size_t i = 0; i < nw.size(); i++) {
      auto o = old.find((uint32_t)cb[nw[i].b] * 512 + nw[i].cell);
      if (o == old.end() || o->second.empty()) return false;
      auto &l = o->second;
      size_t best = 0;
      for (size_t k = 1; k < l.size(); k++) if (len2(B.P[l[k]] - np[i]) < len2(B.P[l[best]] - np[i])) best = k;
      const int v = l[best];
      l.erase(l.begin() + best);
      np[i] = B.P[v];
      was[i] = D.P[v];
      ns[i] = Src();
      for (int t = B.vf[B.vfo[v]] * 2, e = t + 2; t < e; t++) {
        int c[3];
        corners(t, c);
        for (int k = 0; k < 3; k++) if (c[k] == v) { ns[i].tri = t; for (int j = 0; j < 3; j++) ns[i].w[j] = j == k ? 1.0f : 0.0f; }
      }
    }
    std::unordered_set<int> left;
    for (auto &o : old) left.insert(o.second.begin(), o.second.end());
    std::unordered_set<int> todo = left;
    while (!todo.empty()) {  // a piece of them. Its first face along x tells whether it is a hollow
      std::vector<int> l{*todo.begin()};
      todo.erase(todo.begin());
      int first = INT_MAX;
      bool hollow = false;
      for (size_t i = 0; i < l.size(); i++)
        for (int k = B.vfo[l[i]]; k < B.ve(l[i]); k++) {
          const int f = B.vf[k];
          for (int j = 0; j < 4; j++) {
            const int w = B.fv[(size_t)f * 4 + j];
            if (!left.count(w)) return false;
            if (todo.erase(w)) l.push_back(w);
          }
          int b, q;
          if (alongX(f, b, q) <= 0) continue;
          const int x = D.at[b] % D.n[0] * 8 + (q & 7);
          if (x < first) { first = x; hollow = inside(b, q); }
        }
      if (!hollow) return false;
    }
    return true;
  }
  std::vector<V3> was;  // where new vertices were after the last remesh, when not where they are
  // Onto the wall of the cut, when that is closer than the old surface.
  V3 ontoCut(V3 p, V3 n, V3 to, Src &src, const std::vector<Swath::Seg> &sg) const {
    V3 g, q = p;
    if (std::fabs(cut->at(p, &g, sg.data(), sg.size())) > 4 * h) return to;
    for (int k = 0; k < 2; k++) { float f = cut->at(q, &g, sg.data(), sg.size()); q = q - g * std::clamp(f, -2 * h, 2 * h); }
    if (dot(n, g) >= 0) return to;  // the wall looks into the cut
    if (src.tri >= 0 && len2(to - p) <= len2(q - p) && cut->at(to, nullptr, sg.data(), sg.size()) > -0.05f * h) return to;
    src = Src();
    return q;
  }
  // Beside a hole: takes away what is less than three points thick and within three steps of the given places. Else skins
  // and burrs, which the lattice cannot show whole, would be left as shreds.
  void trimSkins(const std::vector<V3> &at) {
    using Rows = std::array<std::array<uint32_t, 24>, 24>;
    std::unordered_map<int, Bits> pin;
    for (V3 p : at) {
      V3 g = grid(p);
      int x = (int)std::lround(g.x), y = (int)std::lround(g.y), z = (int)std::lround(g.z);
      if (x < 0 || y < 0 || z < 0 || (x >> 3) >= D.n[0] || (y >> 3) >= D.n[1] || (z >> 3) >= D.n[2]) continue;
      int b = D.top[place(x >> 3, y >> 3, z >> 3)];
      if (b >= 0) pin.try_emplace(b, Bits{}).first->second[z & 7] |= 1ull << ((y & 7) * 8 + (x & 7));
    }
    std::vector<int> l;
    for (auto &k : pin) l.push_back(k.first);
    l = around(l, false);
    std::vector<Bits> out(l.size());
    pfor((int)l.size(), 8, [&](int i) {
      out[i] = {};
      int p = D.at[l[i]], bx = p % D.n[0], by = p / D.n[0] % D.n[1], bz = p / D.n[0] / D.n[1];
      static const Bits none = {}, full = {~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull};
      Rows in = {}, near = {}, solid = {}, t;  // three blocks each way. solid: without a block, nothing can change there
      for (int e = 0; e < 27; e++) {
        int x = e % 3, y = e / 3 % 3, z = e / 9, X = bx + x - 1, Y = by + y - 1, Z = bz + z - 1;
        if (X < 0 || Y < 0 || Z < 0 || X >= D.n[0] || Y >= D.n[1] || Z >= D.n[2]) continue;
        int b = D.top[place(X, Y, Z)];
        const uint64_t *w = b >= 0 ? points(b) : b == -2 ? full.data() : none.data(), *n = none.data();
        if (b >= 0) { auto f = pin.find(b); if (f != pin.end()) n = f->second.data(); }
        for (int k = 0; k < 8; k++) for (int j = 0; j < 8; j++) {
          in[z * 8 + k][y * 8 + j] |= (uint32_t)(w[k] >> (j * 8) & 255) << (x * 8);
          near[z * 8 + k][y * 8 + j] |= (uint32_t)(n[k] >> (j * 8) & 255) << (x * 8);
          if (b == -2) solid[z * 8 + k][y * 8 + j] |= 255u << (x * 8);
        }
      }
      auto spread = [&](Rows &a, int from) {  // to all 26 around, right from there to 23 - from
        for (int z = from; z < 24 - from; z++) for (int y = from; y < 24 - from; y++) {
          uint32_t r = 0;
          for (int k = -1; k < 2; k++) for (int j = -1; j < 2; j++) r |= a[z + k][y + j];
          t[z][y] = r | r << 1 | r >> 1;
        }
        for (int z = from; z < 24 - from; z++) for (int y = from; y < 24 - from; y++) a[z][y] = t[z][y];
      };
      spread(near, 5); spread(near, 6); spread(near, 7);
      Rows core = {};
      for (int z = 7; z < 17; z++) for (int y = 7; y < 17; y++) core[z][y] = in[z][y] & in[z][y] << 1 & in[z][y] >> 1 & in[z][y - 1] & in[z][y + 1] & in[z - 1][y] & in[z + 1][y];
      spread(core, 8);
      spread(solid, 8);
      for (int k = 0; k < 8; k++) for (int j = 0; j < 8; j++) {
        uint32_t r = in[k + 8][j + 8] & near[k + 8][j + 8] & ~core[k + 8][j + 8] & ~solid[k + 8][j + 8];
        out[i][k] |= (uint64_t)(r >> 8 & 255) << (j * 8);
      }
    });
    for (size_t i = 0; i < l.size(); i++) for (int k = 0; k < 8; k++) if (out[i][k]) {
      int q = touchBlock(l[i]);
      LS[q][k] &= ~out[i][k];
      LQ[q][k] |= out[i][k];
    }
    l.clear();
    for (auto &k : pin) l.push_back(k.first);
    std::sort(l.begin(), l.end());
    crumbs(l);
  }
  // Takes away loose parts that reach into the listed blocks, when they are an eighth of the brush each way or less.
  void crumbs(const std::vector<int> &l) {
    const float side = s.reach * inv / 8;
    const size_t MOST = (size_t)std::clamp(side * side * side, 1500.0f, 30000.0f);
    std::unordered_map<int, Bits> seen, big;  // big: part of something larger
    std::vector<std::pair<int, int>> q;       // block, point
    for (int b0 : l)
      for (int k = 0; k < 8; k++) {
        Bits &have = seen.try_emplace(b0, Bits{}).first->second;
        for (uint64_t w; (w = points(b0)[k] & ~have[k]) != 0;) {
          int c0 = k * 64 + (int)_tzcnt_u64(w);
          have[k] |= w & (0 - w);
          q.assign(1, {b0, c0});
          bool part = false;
          for (size_t i = 0; i < q.size() && !part; i++) {
            const int b = q[i].first, c = q[i].second;
            for (int e = 0; e < 6; e++) {
              static const int go[6][3] = {{-1, 0, 0}, {1, 0, 0}, {0, -1, 0}, {0, 1, 0}, {0, 0, -1}, {0, 0, 1}};
              int j, n;
              if (!at3x(b, (c & 7) + go[e][0], (c >> 3 & 7) + go[e][1], (c >> 6) + go[e][2], j, n)) { part = part || j == -2; continue; }
              const uint64_t bit = 1ull << (n & 63);
              if (!(points(j)[n >> 6] & bit)) continue;
              uint64_t &s = seen.try_emplace(j, Bits{}).first->second[n >> 6];
              if (s & bit) { auto f = big.find(j); part = part || (f != big.end() && f->second[n >> 6] & bit); continue; }
              s |= bit;
              q.push_back({j, n});
            }
            part = part || q.size() > MOST;
          }
          for (auto &p : q) if (part) big.try_emplace(p.first, Bits{}).first->second[p.second >> 6] |= 1ull << (p.second & 63); else set(p.first, p.second, false);
        }
      }
  }

  // ---- cells
  std::vector<int> cb, fb;    // blocks with cells that change, and those with blocks around them. loc2: number in fb
  std::vector<int> cof;       // per fb: its number in cb, or -1
  Buf<uint8_t> fc, cc;        // cells of fb; per cb: whether each cell changes
  bool makeCellsHere() {
    for (int pass = 0; pass < 64; pass++) {
      for (int b : fb) D.loc2[b] = -1;
      cb = around(changedBlocks(), true);
      cc.alloc(cb.size() * 512);
      std::vector<uint8_t> any(cb.size(), 0);
      ofChanges = true;
      pfor((int)cb.size(), 16, [&](int i) { cells(cb[i], cc.p + (size_t)i * 512, [&](int b) { return changes(b); }); for (int c = 0; c < 512; c++) if (cc[(size_t)i * 512 + c]) { any[i] = 1; break; } });
      ofChanges = false;
      size_t n = 0;
      for (size_t i = 0; i < cb.size(); i++) if (any[i]) { if (n != i) std::memcpy(cc.p + n * 512, cc.p + i * 512, 512); cb[n++] = cb[i]; }
      cb.resize(n);
      fb = around(cb, false);
      for (size_t i = 0; i < fb.size(); i++) D.loc2[fb[i]] = (int)i;
      cof.assign(fb.size(), -1);
      for (size_t i = 0; i < cb.size(); i++) cof[D.loc2[cb[i]]] = (int)i;
      fc.alloc(fb.size() * 512);
      pfor((int)fb.size(), 16, [&](int i) { cells(fb[i], fc.p + (size_t)i * 512, [&](int b) { return points(b); }); });
      std::mutex m;
      std::vector<std::array<int, 4>> fill;
      pfor((int)fb.size(), 16, [&](int f) {
        const uint8_t *c0 = fc.p + (size_t)f * 512;
        for (int c = 0; c < 512; c++) {
          if (!(c & 7) && even(c0 + c)) { c += 7; continue; }
          int t = T.twice[c0[c]];
          if (!(t & 0b101010)) continue;
          int p[3] = {c & 7, c >> 3 & 7, c >> 6};
          for (int a = 0; a < 3; a++) {
            if (!(t >> (a * 2 + 1) & 1)) continue;
            int q[3] = {p[0], p[1], p[2]}, i, k;
            q[a]++;
            if (!at3x(fb[f], q[0], q[1], q[2], i, k) || D.loc2[i] < 0 || !(T.twice[fc[(size_t)D.loc2[i] * 512 + k]] >> (a * 2) & 1)) continue;
            int u = (a + 1) % 3;
            if (c0[c] >> (1 << a) & 1) q[u]++;
            std::lock_guard<std::mutex> l(m);
            fill.push_back({fb[f], q[0], q[1], q[2]});
          }
        }
      });
      if (fill.empty()) return true;
      for (auto &f : fill) { int i, k; if (!at3x(f[0], f[1], f[2], f[3], i, k)) return false; set(i, k, true); }
    }
    return false;
  }

  // ---- the new part of the mesh. Vertices: one of the level, or -1 - number of a new one.
  struct Fresh { int b, cell, sheet; };
  std::vector<Fresh> nw;
  std::vector<int> nwFirst;                  // per cb
  std::vector<std::vector<int>> ids;         // per cb
  Buf<uint16_t> firsts;                      // per cb: 512
  std::vector<std::array<int, 4>> nf;        // new faces
  std::vector<int> nfBlock;                  //   the number in cb of a block close to each
  bool build() {
    const size_t n = cb.size();
    ids.resize(n);
    firsts.alloc(n * 512);
    nwFirst.assign(n + 1, 0);
    std::vector<std::vector<int>> gone(n);
    pfor((int)n, 16, [&](int i) {
      const int b = cb[i];
      const uint8_t *c = fc.p + (size_t)D.loc2[b] * 512, *ch = cc.p + (size_t)i * 512;
      const uint16_t *f = D.first.p + (size_t)b * 512;
      uint16_t *to = firsts.p + (size_t)i * 512;
      int k = 0;
      for (int q = 0; q < 512; q++) {
        to[q] = (uint16_t)ids[i].size();
        int e = D.cnt[b] ? (q < 511 ? f[q + 1] : D.cnt[b]) : 0;
        if (!ch[q]) { for (int j = f[q]; j < e; j++) ids[i].push_back(D.id[D.start[b] + j]); continue; }
        for (int j = f[q]; j < e; j++) gone[i].push_back(D.id[D.start[b] + j]);
        for (int j = 0; j < T.n[c[q]]; j++) ids[i].push_back(-1 - k++);
      }
      nwFirst[i + 1] = k;
    });
    for (size_t i = 0; i < n; i++) { nwFirst[i + 1] += nwFirst[i]; removed.insert(removed.end(), gone[i].begin(), gone[i].end()); }
    nw.resize(nwFirst[n]);
    pfor((int)n, 16, [&](int i) {
      const uint8_t *c = fc.p + (size_t)D.loc2[cb[i]] * 512, *ch = cc.p + (size_t)i * 512;
      int k = nwFirst[i];
      for (int &v : ids[i]) if (v < 0) v -= nwFirst[i];
      for (int q = 0; q < 512; q++) if (ch[q]) for (int j = 0; j < T.n[c[q]]; j++) nw[k++] = {i, q, j};
    });
    for (int v : removed) D.flag[v] |= REMOVED;
    std::vector<std::vector<std::array<int, 4>>> per(fb.size());
    std::vector<int> near(fb.size(), 0);
    std::atomic<bool> torn{false};
    pfor((int)fb.size(), 16, [&](int i) {
      const uint8_t *c0 = fc.p + (size_t)i * 512;
      int by[8], bc[8], some = -1;
      for (int k = 0; k < 8; k++) {
        int c, b;
        by[k] = at3x(fb[i], -(k & 1), -(k >> 1 & 1), -(k >> 2), b, c) ? b : -1;
        bc[k] = by[k] >= 0 && D.loc2[by[k]] >= 0 ? cof[D.loc2[by[k]]] : -1;
        if (some < 0) some = bc[k];
      }
      if (some < 0) return;  // no cell around here changes
      near[i] = some;
      static constexpr int turn[4][2] = {{1, 1}, {0, 1}, {0, 0}, {1, 0}};
      for (int c = 0; c < 512; c++) {
        if (!(c & 7) && even(c0 + c)) { c += 7; continue; }
        int k = c0[c];
        if (k == 0 || k == 255) continue;
        int in = k & 1;
        for (int a = 0; a < 3; a++) {
          if ((k >> (1 << a) & 1) == in) continue;
          std::array<int, 4> o;
          bool fresh = false, bad = false;
          int cell[4], blk[4];
          for (int j = 0; j < 4; j++) {
            int u = turn[in ? j : 3 - j][0], v = turn[in ? j : 3 - j][1], p[3] = {c & 7, c >> 3 & 7, c >> 6};
            p[(a + 1) % 3] -= u;
            p[(a + 2) % 3] -= v;
            blk[j] = (p[0] < 0) | (p[1] < 0) << 1 | (p[2] < 0) << 2;
            cell[j] = (p[2] & 7) * 64 + (p[1] & 7) * 8 + (p[0] & 7);
            bad = bad || by[blk[j]] < 0;
            fresh = fresh || (bc[blk[j]] >= 0 && cc[(size_t)bc[blk[j]] * 512 + cell[j]]);
          }
          if (!fresh) continue;
          if (bad) { torn = true; continue; }
          for (int j = 0; j < 4; j++) {
            int u = turn[in ? j : 3 - j][0], v = turn[in ? j : 3 - j][1], b = by[blk[j]], x = bc[blk[j]];
            int s = D.loc2[b];
            if (s < 0) { torn = true; break; }
            int sheet = T.of[fc[(size_t)s * 512 + cell[j]]][a * 4 + u + 2 * v];
            o[j] = x >= 0 ? ids[x][firsts[(size_t)x * 512 + cell[j]] + sheet] : D.id[D.start[b] + D.first[(size_t)b * 512 + cell[j]] + sheet];
          }
          per[i].push_back(o);
        }
      }
    });
    if (torn) return false;
    size_t k = 0;
    for (auto &p : per) k += p.size();
    nf.resize(k); nfBlock.resize(k);
    std::vector<size_t> to(per.size() + 1, 0);
    for (size_t i = 0; i < per.size(); i++) to[i + 1] = to[i] + per[i].size();
    pfor((int)per.size(), 64, [&](int i) { std::copy(per[i].begin(), per[i].end(), nf.begin() + to[i]); std::fill(nfBlock.begin() + to[i], nfBlock.begin() + to[i + 1], near[i]); });
    return true;
  }

  // ---- where the new vertices are
  Buf<V3> np, nn;
  std::vector<Src> ns;
  std::vector<int> aroundFirst, aroundFace;  // new vertex -> new faces: it has no others
  V3 pos(int v) const { return v < 0 ? np[-1 - v] : B.P[v]; }
  void listHere() {  // as listNear, for the blocks in cb
    std::vector<uint8_t> want(cb.size(), 0);
    int lo0[3] = {INT_MAX, INT_MAX, INT_MAX}, hi0[3] = {-1, -1, -1};
    for (size_t i = 0; i < cb.size(); i++) {
      if (nwFirst[i] == nwFirst[i + 1]) continue;
      want[i] = 1;
      int p = D.at[cb[i]], x[3] = {p % D.n[0], p / D.n[0] % D.n[1], p / D.n[0] / D.n[1]};
      for (int k = 0; k < 3; k++) { lo0[k] = std::min(lo0[k], x[k]); hi0[k] = std::max(hi0[k], x[k]); }
    }
    auto wanted = [&](size_t p) { int b = D.top[p]; if (b < 0 || D.loc2[b] < 0) return -1; int i = cof[D.loc2[b]]; return i >= 0 && want[i] ? i : -1; };
    std::vector<uint8_t> use(B.ch.size(), 0);
    pfor((int)B.ch.size(), 8, [&](int c) {
      if (B.ch[c].deadF == B.ch[c].f1 - B.ch[c].f0) return;
      int lo[3], hi[3];
      blocksOf(c, 2, lo, hi);
      for (int k = 0; k < 3; k++) { lo[k] = std::max(lo[k], lo0[k]); hi[k] = std::min(hi[k], hi0[k]); }
      for (int z = lo[2]; z <= hi[2] && !use[c]; z++) for (int y = lo[1]; y <= hi[1] && !use[c]; y++) for (int x = lo[0]; x <= hi[0]; x++) if (wanted(place(x, y, z)) >= 0) { use[c] = 1; break; }
    });
    std::vector<int> cs;
    for (int c = 0; c < (int)use.size(); c++) if (use[c]) cs.push_back(c);
    constexpr int PART = 8192;  // triangles of the tool
    std::vector<std::vector<std::pair<int, int>>> got(cs.size() + (toolTris() + PART - 1) / PART);  // block, face or -1 - triangle
    pblocks(toolTris(), PART, [&](int64_t a, int64_t b) {
      auto &l = got[cs.size() + a / PART];
      for (int64_t t = a + own(); t < b + own(); t++) {
        int v[3];
        corners0(base, (int)t, v);
        blocksAt(grid(at3(base, v[0])), grid(at3(base, v[1])), grid(at3(base, v[2])), 1.5f, [&](size_t p) { int j = wanted(p); if (j >= 0) l.push_back({j, -1 - (int)t}); });
      }
    });
    const V3 off = grid({0, 0, 0});
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      const __m128 I = _mm_set1_ps(inv), O = set3(off);
      for (int q = k.f0; q < k.f1; q++) {
        const int *v = B.fv.p + (size_t)q * 4;
        if (v[0] == v[1]) continue;
        __m128 p0 = load3(B.P[v[0]]), p1 = load3(B.P[v[1]]), p2 = load3(B.P[v[2]]), p3 = load3(B.P[v[3]]);
        V3 a = get3(_mm_add_ps(_mm_mul_ps(_mm_min_ps(_mm_min_ps(p0, p1), _mm_min_ps(p2, p3)), I), O));
        V3 b = get3(_mm_add_ps(_mm_mul_ps(_mm_max_ps(_mm_max_ps(p0, p1), _mm_max_ps(p2, p3)), I), O));
        int lo[3], hi[3];
        int64_t many = 1;
        for (int e = 0; e < 3; e++) {
          lo[e] = std::max(lo0[e], (int)std::floor(((&a.x)[e] - 1.5f) * 0.125f));
          hi[e] = std::min(hi0[e], (int)std::floor(((&b.x)[e] + 1.5f) * 0.125f));
          many *= std::max(0, hi[e] - lo[e] + 1);
        }
        if (many > 8) {
          for (int t = q * 2; t < q * 2 + 2; t++) {
            int w[3];
            corners0(B.P.p, t, w);
            blocksAt(grid(B.P[w[0]]), grid(B.P[w[1]]), grid(B.P[w[2]]), 1.5f, [&](size_t p) { int j = wanted(p); if (j >= 0) got[i].push_back({j, -1 - t}); });
          }
          continue;
        }
        for (int z = lo[2]; z <= hi[2]; z++) for (int y = lo[1]; y <= hi[1]; y++) for (int x = lo[0]; x <= hi[0]; x++) { int j = wanted(place(x, y, z)); if (j >= 0) got[i].push_back({j, q}); }
      }
    });
    lfirst.alloc(cb.size() + 1);
    std::fill(lfirst.p, lfirst.p + lfirst.n, 0);
    for (auto &g : got) for (auto &x : g) lfirst[x.first + 1] += x.second < 0 ? 1 : 2;
    for (size_t i = 0; i < cb.size(); i++) lfirst[i + 1] += lfirst[i];
    list.alloc(lfirst[cb.size()]);
    std::vector<int> to(lfirst.p, lfirst.p + cb.size());
    for (auto &g : got) for (auto &x : g) { if (x.second < 0) list[to[x.first]++] = -1 - x.second; else { list[to[x.first]++] = x.second * 2; list[to[x.first]++] = x.second * 2 + 1; } }
  }
  void findPlaces() {
    const int n = (int)nw.size();
    np.alloc(n); nn.alloc(n);
    ns.assign(n, Src());
    pblocks(n, 4096, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) {
        const Fresh &f = nw[i];
        int p = D.at[cb[f.b]], c = f.cell;
        V3 org{(float)((p % D.n[0] + D.o[0]) * 8), (float)((p / D.n[0] % D.n[1] + D.o[1]) * 8), (float)((p / D.n[0] / D.n[1] + D.o[2]) * 8)};
        np[i] = (org + V3{(float)(c & 7), (float)(c >> 3 & 7), (float)(c >> 6)} + T.mid[fc[(size_t)D.loc2[cb[f.b]] * 512 + c]][f.sheet] + V3{0.5f, 0.5f, 0.5f}) * h;
      }
    });
    aroundFirst.assign((size_t)n + 1, 0);
    for (auto &f : nf) for (int v : f) if (v < 0) aroundFirst[-v]++;
    for (int i = 0; i < n; i++) aroundFirst[i + 1] += aroundFirst[i];
    aroundFace.resize(aroundFirst[n]);
    std::vector<int> to(aroundFirst.begin(), aroundFirst.end() - 1);
    for (int f = 0; f < (int)nf.size(); f++) for (int v : nf[f]) if (v < 0) aroundFace[to[-1 - v]++] = f;
    std::vector<V3> next(n);
    auto relax = [&](float f, bool slide) {
      pblocks(n, 2048, [&](int64_t a, int64_t b) {
        for (int64_t i = a; i < b; i++) {
          V3 g{0, 0, 0};
          int k0 = aroundFirst[i], k1 = aroundFirst[i + 1];
          for (int k = k0; k < k1; k++) { auto &q = nf[aroundFace[k]]; int j = 0; while (q[j] != -1 - (int)i) j++; g += pos(q[(j + 1) & 3]); }
          V3 e = (g * (1.0f / std::max(1, k1 - k0)) - np[i]) * f;
          if (slide) e = e - nn[i] * dot(e, nn[i]);
          next[i] = np[i] + e;
        }
      });
      pblocks(n, 16384, [&](int64_t a, int64_t b) { std::copy(next.begin() + a, next.begin() + b, np.p + a); });
    };
    listHere();
    auto lay = [&] {
      pblocks(n, 2048, [&](int64_t a, int64_t b) {
        for (int64_t i = a; i < b; i++) {
          V3 m{0, 0, 0};
          for (int k = aroundFirst[i]; k < aroundFirst[i + 1]; k++) { auto &q = nf[aroundFace[k]]; m += cross(pos(q[2]) - pos(q[0]), pos(q[3]) - pos(q[1])); }
          nn[i] = norm(m);
        }
      });
      pfor((int)cb.size(), 1, [&](int b) {
        if (nwFirst[b] == nwFirst[b + 1]) return;
        thread_local Near q;
        load(b, q);
        thread_local std::vector<Swath::Seg> sg;
        if (cut) {
          int p = D.at[cb[b]];
          V3 m{(float)((p % D.n[0] + D.o[0]) * 8 + 4), (float)((p / D.n[0] % D.n[1] + D.o[1]) * 8 + 4), (float)((p / D.n[0] / D.n[1] + D.o[2]) * 8 + 4)};
          cut->near(m * h, 16 * h, sg);
        }
        for (int i = nwFirst[b]; i < nwFirst[b + 1]; i++) {
          V3 to = onto(b, q, np[i], nn[i], ns[i]);
          np[i] = cut ? ontoCut(np[i], nn[i], to, ns[i], sg) : to;
        }
      });
    };
    relax(0.7f, false);
    relax(0.7f, false);
    lay();
    relax(0.5f, true);
    lay();
  }

  // ---- putting it in
  int faceChunk(int f) const {
    int a = 0, b = (int)B.ch.size() - 1;
    while (a < b) { int m = (a + b + 1) / 2; if (B.ch[m].f0 <= f) a = m; else b = m - 1; }
    return a;
  }
  static constexpr int NEW_V = CHUNK_FACES + 512;
  // Empty chunks at the end. Returns the first of them.
  int addChunks(int n) {
    const int c0 = (int)B.ch.size(), f0 = B.nf, v0 = B.nv, r0 = B.vfEnd, ROOM = NEW_V * 5;
    B.nf += n * CHUNK_FACES; B.nv += n * NEW_V; B.nc = B.nf * 4; B.vfEnd += n * ROOM;
    B.fv.grow(B.nc); B.vf.grow(B.vfEnd);
    B.P.grow(B.nv); B.N.grow(B.nv); B.D.grow(B.nv); B.M.grow(B.nv); B.vfo.grow(B.nv); B.vn.grow(B.nv); B.vk.grow(B.nv);
    D.P.grow(B.nv); D.cell.grow(B.nv); D.flag.grow(B.nv);
    if (s.grp) s.grp->F.grow(B.nf);
    for (int i = 0; i < n; i++) {
      Chunk k;
      k.f0 = f0 + i * CHUNK_FACES; k.f1 = k.f0 + CHUNK_FACES;
      k.v0 = v0 + i * NEW_V; k.v1 = k.v0 + NEW_V;
      k.deadF = CHUNK_FACES; k.deadV = NEW_V;
      k.r0 = r0 + i * ROOM; k.room = ROOM;
      k.lo = {1e30f, 1e30f, 1e30f}; k.hi = k.lo * -1.0f;
      const int g = (c0 + i) / 32;
      B.ch.push_back(k);
      B.box.push_back({k.lo, k.hi});
      if (g >= (int)B.group.size()) { B.group.push_back({k.lo, k.hi}); B.regroup.push_back(1); }
      B.regroup[g] = 1;
      for (auto *x : {&B.moved, &B.draw, &B.up, &B.refield, &B.dirtyD, &B.topo}) x->push_back(1);
      B.since.push_back(0);
    }
    if (!B.hist.empty()) B.hist.resize(B.ch.size());
    pfor(n, 1, [&](int i) {
      const Chunk &k = B.ch[c0 + i];
      std::fill(B.fv.p + (size_t)k.f0 * 4, B.fv.p + (size_t)k.f1 * 4, k.v0);
      std::fill(B.vf.p + k.r0, B.vf.p + k.r0 + ROOM, 0);
      for (int v = k.v0; v < k.v1; v++) { B.P[v] = B.D[v] = D.P[v] = NOWHERE; B.N[v] = {0, 0, 1}; B.M[v] = 0; B.vfo[v] = k.r0; B.vn[v] = B.vk[v] = D.flag[v] = 0; D.cell[v] = 0; }
      if (s.grp) std::fill(s.grp->F.p + k.f0, s.grp->F.p + k.f1, (uint16_t)1);
    });
    return c0;
  }
  std::unique_ptr<Patch> commit() {
    // The faces that go: those around the vertices that go, each counted at the first of them.
    std::vector<std::vector<int>> part((removed.size() + 2047) / 2048);
    pblocks((int64_t)removed.size(), 2048, [&](int64_t a, int64_t b) {
      auto &l = part[a / 2048];
      for (int64_t i = a; i < b; i++)
        for (int v = removed[i], k = B.vfo[v]; k < B.ve(v); k++) {
          const int *q = B.fv.p + (size_t)B.vf[k] * 4;
          int j = 0;
          while (!(D.flag[q[j]] & REMOVED)) j++;
          if (q[j] == v) l.push_back(B.vf[k]);
        }
    });
    std::vector<int> oldF;
    for (auto &l : part) oldF.insert(oldF.end(), l.begin(), l.end());
    {
      std::mutex m;
      auto rim = [&](int v, std::vector<int> &l) { if (!(D.flag[v] & (REMOVED | BORDER)) && !(_InterlockedOr8((char *)&D.flag[v], BORDER) & BORDER)) l.push_back(v); };
      auto add = [&](std::vector<int> &l) { std::lock_guard<std::mutex> g(m); border.insert(border.end(), l.begin(), l.end()); };
      pblocks((int64_t)oldF.size(), 8192, [&](int64_t a, int64_t b) { std::vector<int> l; for (int64_t i = a; i < b; i++) for (int k = 0; k < 4; k++) rim(B.fv[(size_t)oldF[i] * 4 + k], l); add(l); });
      pblocks((int64_t)nf.size(), 8192, [&](int64_t a, int64_t b) { std::vector<int> l; for (int64_t i = a; i < b; i++) for (int v : nf[i]) if (v >= 0) rim(v, l); add(l); });
      std::sort(border.begin(), border.end());  // the same result every time
    }

    // What is on the tool counts as just made. The seam has two sides: some of what is around it belongs to it.
    std::vector<uint8_t> fresh(op == NONE ? 0 : nw.size(), 0);
    std::unordered_set<int> freshOld;
    if (op != NONE) {
      for (size_t i = 0; i < nw.size(); i++) fresh[i] = ns[i].tri >= own();
      auto is = [&](int v) { return v < 0 ? fresh[-1 - v] != 0 : freshOld.count(v) != 0; };
      std::vector<int> l;
      for (int k = 0; k < 4; k++) {
        std::vector<int> next;
        for (auto &f : nf) { bool x[4]; int n = 0; for (int j = 0; j < 4; j++) n += x[j] = is(f[j]); if (n && n < 4) for (int j = 0; j < 4; j++) if (!x[j] && (x[(j + 1) & 3] || x[(j + 3) & 3])) next.push_back(f[j]); }
        for (int v : l) B.eachNb(v, [&](int w) { if (!(D.flag[w] & REMOVED) && !freshOld.count(w)) next.push_back(w); });
        for (int v : next) if (v < 0) fresh[-1 - v] = 1; else if (freshOld.insert(v).second) l.push_back(v);
      }
    }

    // Free places per chunk. Those of a chunk are used from the lowest on.
    if (!B.loose) { B.loose = true; B.liveV = B.nv; B.liveF = B.nf; }
    struct Room { std::vector<int> f, v; size_t nf = 0, nv = 0; };
    std::unordered_map<int, int> num;
    std::vector<int> tc;
    std::vector<Room> room;
    auto use = [&](int c) { auto [i, is] = num.try_emplace(c, (int)tc.size()); if (is) { tc.push_back(c); room.emplace_back(); } return i->second; };
    {
      int c = -1, r = -1;
      auto chunkF = [&](int f) { if (c < 0 || f < B.ch[c].f0 || f >= B.ch[c].f1) r = use(c = faceChunk(f)); return r; };
      auto chunkV = [&](int v) { if (c < 0 || !B.ch[c].owns(v)) r = use(c = B.chunkOf(v)); return r; };
      for (int f : oldF) { int k = chunkF(f); room[k].f.push_back(f); }
      for (int v : removed) { int k = chunkV(v); room[k].v.push_back(v); }
      for (int v : border) chunkV(v);
      for (int v : freshOld) chunkV(v);
    }
    pfor((int)tc.size(), 1, [&](int i) {
      Chunk &k = B.ch[tc[i]];
      if (k.deadF) for (int f = k.f0; f < k.f1; f++) if (B.dead(f)) room[i].f.push_back(f);
      if (k.deadV) for (int v = k.v0; v < k.v1; v++) if (!B.vn[v]) room[i].v.push_back(v);
      std::sort(room[i].f.begin(), room[i].f.end());
      std::sort(room[i].v.begin(), room[i].v.end());
    });
    // The chunk most of a block was in. Blocks that had nothing take that of the one before.
    std::vector<int> home(cb.size(), -1);
    for (size_t i = 0; i < cb.size(); i++) if (D.cnt[cb[i]]) home[i] = use(B.chunkOf(D.id[D.start[cb[i]] + D.cnt[cb[i]] / 2]));
    int last = -1;
    for (int h : home) if (h >= 0) { last = h; break; }
    for (int &h : home) { if (h < 0) h = last; last = h; }
    std::vector<int> faceAt(nf.size(), -1), vertAt(nw.size(), -1), faceIn(nf.size(), -1), lateF, lateV;
    auto takeF = [&](int r) { Room &k = room[r]; return k.nf < k.f.size() ? k.f[k.nf++] : -1; };
    auto takeV = [&](int r) { Room &k = room[r]; return k.nv < k.v.size() ? k.v[k.nv++] : -1; };
    for (size_t i = 0; i < nf.size(); i++) { int r = home[nfBlock[i]]; if (r >= 0 && (faceAt[i] = takeF(r)) >= 0) faceIn[i] = r; else lateF.push_back((int)i); }
    // Then other places close by, then a chunk that is not full, then a new one.
    size_t from = 0;
    auto anyRoom = [&](bool face) -> int {
      for (; from < room.size(); from++) if (face ? room[from].nf < room[from].f.size() : room[from].nv < room[from].v.size()) return (int)from;
      return -1;
    };
    V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
    for (size_t i = 0; i < np.n; i++) { V3 p = np[i]; lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)}; hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)}; }
    int spare0 = 0, spare1 = 0;  // chunks made at once, when many are needed
    auto more = [&]() -> int {
      int best = spare0 < spare1 ? spare0++ : -1;
      if (best < 0) for (int c = 0; c < (int)B.ch.size(); c++) {
        const Chunk &k = B.ch[c];
        if (k.deadF < 512 || k.deadV < 640 || num.count(c)) continue;
        bool empty = k.deadF == k.f1 - k.f0;
        if (!empty && (k.lo.x > hi.x || k.lo.y > hi.y || k.lo.z > hi.z || k.hi.x < lo.x || k.hi.y < lo.y || k.hi.z < lo.z)) continue;
        if (best < 0 || k.deadF > B.ch[best].deadF) best = c;
      }
      if (best < 0) best = addChunks(1);
      int r = use(best);
      const Chunk &k = B.ch[best];
      for (int f = k.f0; f < k.f1; f++) if (B.dead(f)) room[r].f.push_back(f);
      for (int v = k.v0; v < k.v1; v++) if (!B.vn[v]) room[r].v.push_back(v);
      return r;
    };
    {
      int64_t want = (int64_t)lateF.size(), wantV = (int64_t)nw.size();
      for (auto &r : room) { want -= (int64_t)(r.f.size() - r.nf); wantV -= (int64_t)r.v.size(); }
      want = std::max(want / CHUNK_FACES, wantV / NEW_V);
      if (want > 8) { spare0 = addChunks((int)want); spare1 = spare0 + (int)want; }
    }
    for (int i : lateF) { int r = anyRoom(true); if (r < 0) r = more(); faceAt[i] = takeF(r); faceIn[i] = r; }
    for (int i = 0; i < (int)nw.size(); i++) {
      for (int k = aroundFirst[i]; k < aroundFirst[i + 1] && vertAt[i] < 0; k++) vertAt[i] = takeV(faceIn[aroundFace[k]]);
      if (vertAt[i] < 0) lateV.push_back(i);
    }
    from = 0;
    for (int i : lateV) { int r = anyRoom(false); if (r < 0) r = more(); vertAt[i] = takeV(r); }

    // Save, then write.
    auto rec = std::make_unique<Patch>();
    rec->id = s.id;
    rec->ch.resize(tc.size());
    std::vector<uint8_t> masked(tc.size(), 0);
    pfor((int)tc.size(), 1, [&](int i) {
      Chunk &k = B.ch[tc[i]];
      for (int v = k.v0; v < k.v1 && !masked[i]; v++) masked[i] = B.M[v] != 0;
      rec->ch[i].c = tc[i];
      savePatch(s, rec->ch[i], masked[i] != 0);
    });
    base = B.P.p;  // new chunks may have moved it
    std::vector<float> nm(nw.size(), 0.0f);
    std::vector<uint32_t> nh(nw.size(), 0);  // new points take it from the nearest old one. The walls of a cut, and what is around them, are new
    const uint32_t now = (uint32_t)s.clock << 8;
    pblocks((int64_t)nw.size(), 4096, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) nh[i] = ns[i].tri < 0 ? now : histOf(ns[i]); });
    if (cut) for (auto &f : nf) { bool wall = false; for (int v : f) wall = wall || (v < 0 && ns[-1 - v].tri < 0); if (wall) for (int v : f) if (v < 0) nh[-1 - v] = now; }
    for (size_t i = 0; i < fresh.size(); i++) if (fresh[i]) nh[i] = now;
    std::vector<uint16_t> ng(s.grp ? nf.size() : 0, 1);
    int own1 = 0;  // polygroup of the faces on the tool
    if (s.grp && op != NONE) {
      std::mutex m;
      pblocks((int64_t)s.grp->F.n, 1 << 18, [&](int64_t a, int64_t b) { int x = *std::max_element(s.grp->F.p + a, s.grp->F.p + b); std::lock_guard<std::mutex> k(m); own1 = std::max(own1, x); });
      own1 = std::min(own1 + 1, 65535);
    }
    pblocks((int64_t)nw.size(), 4096, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) nm[i] = maskOf(ns[i]); });
    if (s.grp) pblocks((int64_t)nf.size(), 4096, [&](int64_t a, int64_t b) {
      const uint16_t *g = s.grp->F.p;
      for (int64_t i = a; i < b; i++) {
        int of[4], n = 0, best = 0, votes = 0;
        for (int v : nf[i]) { if (v >= 0) of[n++] = B.vf[B.vfo[v]]; else if (ns[-1 - v].tri >= 0) of[n++] = ns[-1 - v].tri >= own() ? -1 : ns[-1 - v].tri >> 1; }
        for (int &x : of) if (&x < of + n) x = x < 0 ? own1 : g[x];
        for (int x = 0; x < n; x++) { int c = 0; for (int y = 0; y < n; y++) c += of[x] == of[y]; if (c > votes) { votes = c; best = x; } }
        if (n) ng[i] = (uint16_t)of[best];
      }
    });
    // Rows of the vertices around: what is left of the old one, and the new faces.
    auto real = [&](int v) { return v < 0 ? vertAt[-1 - v] : v; };
    struct Row { int v, f; };
    std::vector<std::vector<Row>> rows(tc.size());
    {
      std::vector<int> tcOf(B.ch.size(), -1);
      for (size_t i = 0; i < tc.size(); i++) tcOf[tc[i]] = (int)i;
      constexpr int64_t PIECE = 16384;
      const int64_t first = ((int64_t)border.size() + PIECE - 1) / PIECE, all = first + ((int64_t)nf.size() + PIECE - 1) / PIECE;
      std::vector<std::vector<std::vector<Row>>> piece(all);
      pfor((int)all, 1, [&](int j) {
        auto &out = piece[j];
        out.resize(tc.size());
        int c = -1, r = -1;
        auto in = [&](int v) { if (c < 0 || !B.ch[c].owns(v)) r = tcOf[c = B.chunkOf(v)]; return r; };
        if (j < first) {
          for (int64_t i = j * PIECE; i < std::min<int64_t>((j + 1) * PIECE, border.size()); i++) {
            int v = border[i], k = in(v);
            for (int x = B.vfo[v]; x < B.ve(v); x++) { const int *q = B.fv.p + (size_t)B.vf[x] * 4; if (!((D.flag[q[0]] | D.flag[q[1]] | D.flag[q[2]] | D.flag[q[3]]) & REMOVED)) out[k].push_back({v, B.vf[x]}); }
          }
        } else
          for (int64_t i = (j - first) * PIECE; i < std::min<int64_t>((j - first + 1) * PIECE, nf.size()); i++) for (int v : nf[i]) { int w = real(v); out[in(w)].push_back({w, faceAt[i]}); }
      });
      pfor((int)tc.size(), 1, [&](int i) { for (auto &q : piece) rows[i].insert(rows[i].end(), q[i].begin(), q[i].end()); });
    }
    pfor((int)rows.size(), 1, [&](int i) { std::sort(rows[i].begin(), rows[i].end(), [](const Row &a, const Row &b) { return a.v != b.v ? a.v < b.v : a.f < b.f; }); });
    pblocks((int64_t)oldF.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) { int f = oldF[i]; for (int k = 0; k < 4; k++) B.fv[(size_t)f * 4 + k] = -1; if (s.grp) s.grp->F[f] = 1; } });
    pblocks((int64_t)removed.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) { int v = removed[i]; B.vn[v] = B.vk[v] = 0; B.P[v] = D.P[v] = NOWHERE; B.M[v] = 0; } });
    pblocks((int64_t)nf.size(), 8192, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) { for (int k = 0; k < 4; k++) B.fv[(size_t)faceAt[i] * 4 + k] = real(nf[i][k]); if (s.grp) s.grp->F[faceAt[i]] = ng[i]; } });
    pblocks((int64_t)nw.size(), 8192, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) { int v = vertAt[i]; B.P[v] = np[i]; D.P[v] = was.empty() ? np[i] : was[i]; B.M[v] = nm[i]; D.cell[v] = (uint32_t)cb[nw[i].b] * 512 + nw[i].cell; }
    });
    if (!B.hist.empty() || std::any_of(nh.begin(), nh.end(), [](uint32_t x) { return x != 0; })) {
      B.hist.resize(B.ch.size());
      int c = 0;
      auto put = [&](int v, uint32_t x) { if (!B.ch[c].owns(v)) c = B.chunkOf(v); if (x || !B.hist[c].empty()) B.histOf(c)[v - B.ch[c].v0] = x; };
      for (int v : removed) put(v, 0);
      for (size_t i = 0; i < nw.size(); i++) put(vertAt[i], nh[i]);
      for (int v : freshOld) put(v, now);
    }
    std::vector<Buf<int>> vf(tc.size());
    std::vector<int> need(tc.size(), 0);
    pfor((int)tc.size(), 1, [&](int i) {  // new rows, one after the other, from the start of those of the chunk
      Chunk &k = B.ch[tc[i]];
      for (int f = k.f0; f < k.f1; f++) if (B.fv[(size_t)f * 4] < 0) for (int j = 0; j < 4; j++) B.fv[(size_t)f * 4 + j] = k.v0;
      auto &r = rows[i];
      size_t n = 0;
      for (int v = k.v0; v < k.v1; v++) n += B.vn[v];
      vf[i].alloc(n + r.size() + 1);
      size_t at = 0;
      int o = 0;
      for (int v = k.v0; v < k.v1; v++) {
        int a = o;
        if (at < r.size() && r[at].v == v) for (; at < r.size() && r[at].v == v; at++) vf[i][o++] = r[at].f;
        else for (int j = B.vfo[v], e = B.ve(v); j < e; j++) vf[i][o++] = B.vf[j];
        B.vfo[v] = a;  // counted from the first for now
        B.vn[v] = (uint8_t)std::min(255, o - a);
      }
      need[i] = o;
    });
    for (size_t i = 0; i < tc.size(); i++) {
      Chunk &k = B.ch[tc[i]];
      if (need[i] <= k.room) continue;
      k.r0 = B.vfEnd;
      k.room = need[i] + need[i] / 4;
      B.vfEnd += k.room;
      B.vf.grow(B.vfEnd);
      std::fill(B.vf.p + k.r0, B.vf.p + B.vfEnd, 0);
    }
    pfor((int)tc.size(), 1, [&](int i) {
      Chunk &k = B.ch[tc[i]];
      std::memcpy(B.vf.p + k.r0, vf[i].p, (size_t)need[i] * 4);
      for (int v = k.v0; v < k.v1; v++) B.vfo[v] += k.r0;
    });
    pfor((int)tc.size(), 1, [&](int i) {
      std::vector<int> r;
      int last = -1;
      for (auto &x : rows[i]) if (x.v != last) B.vertexKind(last = x.v, r);
      relink(B, tc[i]);
    });

    // The lattice.
    for (int b : cb) touchBlock(b);
    rec->bl.resize(lb.size());
    std::vector<int> begin(cb.size());
    for (size_t i = 0; i < cb.size(); i++) {
      int n = (int)ids[i].size();
      begin[i] = n > D.room[cb[i]] ? D.idEnd : -1;
      if (begin[i] >= 0) D.idEnd += n + n / 4 + 8;
    }
    D.id.grow(D.idEnd);
    pfor((int)lb.size(), 32, [&](int i) {
      Patch::Bl &k = rec->bl[i];
      const int b = k.b = lb[i], f = D.loc2[b], c = f >= 0 ? cof[f] : -1;
      std::memcpy(k.S, D.S.p + (size_t)b * 8, 64);
      std::memcpy(D.S.p + (size_t)b * 8, LS[i].data(), 64);
      if (c < 0) return;
      k.whole = true;
      k.start = D.start[b]; k.cnt = D.cnt[b]; k.room = D.room[b];
      k.id.assign(D.id.p + k.start, D.id.p + k.start + k.cnt);
      k.first.alloc(512);
      std::memcpy(k.first.p, D.first.p + (size_t)b * 512, 1024);
      int n = (int)ids[c].size();
      if (begin[c] >= 0) { D.start[b] = begin[c]; D.room[b] = n + n / 4 + 8; }
      D.cnt[b] = n;
      for (int j = 0; j < n; j++) D.id[D.start[b] + j] = real(ids[c][j]);
      std::memcpy(D.first.p + (size_t)b * 512, firsts.p + (size_t)c * 512, 1024);
    });
    auto top = [&](int p, int was) { rec->top.push_back({{p % D.n[0] + D.o[0], p / D.n[0] % D.n[1] + D.o[1], p / D.n[0] / D.n[1] + D.o[2]}, was}); };
    for (auto &t : added) top(t.first, t.second);
    for (auto &t : flips) top(t.first, t.second);
    if (B.mixed) { rec->num = std::move(B.origV); B.mixed = false; }
    done = true;

    pfor((int)tc.size(), 1, [&](int i) {
      int c = tc[i];
      B.chunkNormals(c);
      B.draw[c] = 2;
      B.moved[c] = B.dirtyD[c] = B.topo[c] = 1;
    });
    return rec;
  }
};

static void finishPatch(Session &s, std::unique_ptr<Patch> rec) {
  countLive(s);
  if (s.grp && s.gv.src == s.grp && s.gv.lv == s.lv[0]) { s.gv.F = s.grp->F.p; for (auto &k : rec->ch) s.gv.repaint(k.c); }
  s.recV.clear(); s.recC.clear(); s.recF.clear(); s.mixV.clear(); s.mixC.clear();
  s.id = s.nextStack++;
  Undo u;
  u.kind = Undo::PATCH;
  u.patch = std::move(rec);
  s.push(std::move(u));
  s.version++;
}

static bool mostlyEmpty(const Level &B) { return B.loose && B.nf / 2 > B.liveF + 4 * CHUNK_FACES; }  // places, not vertices
struct With { Session *tool; const float *m; Remesher::Op op; };  // see Remesher::loadTool()
// Returns 0: nothing changed, 2: done, -1: this has to be done the other way.
// cut: takes that away as well. with: another object to combine it with. hole: where a stroke came out on the far side. Then also when so much has changed that doing all would be as fast.
static int patch(Session &s, int res, const CellTable &T, const std::vector<V3> *hole = nullptr, const Swath *cut = nullptr, const With *with = nullptr) {
  if (s.nl() != 1 || s.mt || s.hide || !s.ls.layers.empty()) return -1;
  Level &B = s.L();
  if (!B.dyn || !B.dyn->live || B.dyn->res != res || !B.closed || !B.quads) return -1;
  size_t n = B.ch.size(), hit = 0;
  for (uint8_t x : B.since) hit += x;
  if (!hole && !with && n > 16 && hit * 2 > n) return -1;  // so much that doing all is as fast
  if (mostlyEmpty(B)) return -1;
  if (B.nf > 190000000 || B.vf.n > 1900000000) return -1;
  fitPlaces(s);
  Patcher p(s, T);
  p.cut = cut;
  bool moves = p.findMoves();
  if (with && p.flagged.size() * 2 > (size_t)B.verts()) return -1;
  if (!moves && !cut && !with) { std::fill(B.since.begin(), B.since.end(), 0); return 0; }
  if (with) p.loadTool(*with->tool, with->m, with->op);
  if ((moves || p.op == Remesher::UNION) && !p.fitGrid()) return -1;
  if (moves) {
    p.mark();
    if (!p.wind()) return -1;
    if (hole && !cut) p.trimSkins(*hole);
  }
  if (cut && !p.erase() && !moves) return 0;
  if (with && !p.join() && !moves) return 0;
  if (p.much) return -1;
  p.specks();
  if (!p.makeCellsHere() || !p.build()) return -1;
  if (p.nf.empty() && p.removed.size() >= (size_t)B.verts()) return -1;  // nothing would be left
  p.findPlaces();
  auto rec = p.commit();
  std::fill(B.since.begin(), B.since.end(), 0);
  B.dyn->gap = 0;
  finishPatch(s, std::move(rec));
  return 2;
}

// Deletes the hidden faces where they are, when they are whole pieces of a remeshed sculpt. The rest stays as it is, and
// can be remeshed in places and carved right away. maps: tells where the rest was in the mesh before.
static bool deletePieces(Session &s, bool maps) {
  if (s.nl() != 1 || s.mt || !s.hide || !s.ls.layers.empty()) return false;
  Level &B = s.L();
  if (!B.dyn || !B.dyn->live || !B.closed || !B.quads || B.nf > 190000000 || B.vf.n > 1900000000) return false;
  const HideView *H = s.hidden();
  static const CellTable T;
  fitPlaces(s);
  Patcher p(s, T);
  if (!H || !p.drop(*H) || !p.makeCellsHere() || !p.build()) return false;
  if (p.removed.size() >= (size_t)B.verts()) return false;
  p.findPlaces();
  if (!p.keepRest(*H) || (maps && !p.nw.empty())) return false;
  std::vector<int> ov, of;
  if (maps) {
    B.number();
    ov.assign(B.origV.p, B.origV.p + B.nv);
    of.assign(B.origF.p, B.origF.p + B.nf);
  }
  s.setHide(nullptr);
  H = nullptr;
  const bool pending = std::any_of(B.since.begin(), B.since.end(), [](uint8_t x) { return x != 0; });
  std::unique_ptr<Patch> rec;
  try { rec = p.commit(); }
  catch (...) { if (!p.done) { s.doUndo(); s.redo.clear(); } throw; }
  if (pending) for (auto &k : rec->ch) B.since[k.c] = 1;
  finishPatch(s, std::move(rec));
  s.undo.back().chain = true;  // with showing the rest
  if (maps) {
    B.number();
    s.recV.resize(B.liveV); s.recF.resize(B.liveF); s.recC.resize((size_t)B.liveF * 4);
    pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) if (B.origV[v] >= 0) s.recV[B.origV[v]] = ov[v]; });
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) if (int o = B.origF[f]; o >= 0) { s.recF[o] = of[f]; for (int k = 0; k < 4; k++) s.recC[(size_t)o * 4 + k] = of[f] * 4 + k; } });
  }
  return true;
}

// For tests.
static void checkLoose(Session &s) {
  auto fail = [](const char *what, int64_t at) { throw std::runtime_error(std::string("check: ") + what + " " + std::to_string(at)); };
  if (s.nl() != 1 || s.lv[0]->vn.empty()) return;
  Level &B = *s.lv[0];
  if (!B.hist.empty() && B.hist.size() != B.ch.size()) fail("history", -1);
  for (size_t c = 0; c < B.hist.size(); c++) {
    if (B.hist[c].empty()) continue;
    if ((int)B.hist[c].n != B.ch[c].v1 - B.ch[c].v0) fail("history size", c);
    for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) { uint32_t h = B.hist[c][v - B.ch[c].v0]; if ((int)(h >> 8) > s.clock || (h && B.gone(v))) fail("history of vertex", v); }
  }
  std::vector<int> deg(B.nv, 0);
  int f0 = 0, v0 = 0, lf = 0, lv = 0;
  for (size_t c = 0; c < B.ch.size(); c++) {
    Chunk &k = B.ch[c];
    if (k.f0 != f0 || k.v0 != v0) fail("ranges", c);
    f0 = k.f1; v0 = k.v1;
    int df = 0, dv = 0;
    for (int f = k.f0; f < k.f1; f++) {
      if (B.dead(f)) { df++; continue; }
      for (int j = 0; j < 4; j++) {
        int v = B.fv[(size_t)f * 4 + j];
        if (v < 0 || v >= B.nv || !B.vn[v]) fail("face uses an empty vertex", f);
        deg[v]++;
        if (std::find(B.vf.p + B.vfo[v], B.vf.p + B.ve(v), f) == B.vf.p + B.ve(v)) fail("row misses a face", v);
        if (!k.owns(v) && !std::binary_search(k.foreign.begin(), k.foreign.end(), v)) fail("foreign", v);
      }
    }
    for (int v = k.v0; v < k.v1; v++) {
      dv += !B.vn[v];
      if (B.vn[v] && (B.vfo[v] < k.r0 || B.ve(v) > k.r0 + k.room)) fail("row outside of its chunk", v);
      if (B.vn[v] && !(std::fabs(B.P[v].x) < 1e17f)) fail("vertex without a place", v);
    }
    if (df != k.deadF || dv != k.deadV) fail("empty places", c);
    lf += k.f1 - k.f0 - df; lv += k.v1 - k.v0 - dv;
    std::vector<int> own;
    for (int v : k.foreign) own.push_back(B.chunkOf(v));
    std::sort(own.begin(), own.end());
    own.erase(std::unique(own.begin(), own.end()), own.end());
    if (own != k.owners) fail("owners", c);
  }
  if (f0 != B.nf || v0 != B.nv) fail("ends", f0);
  for (int v = 0; v < B.nv; v++) if (deg[v] != B.vn[v]) fail("row length", v);
  if (B.loose && (lf != B.liveF || lv != B.liveV)) fail("counts", lf);
  Dyna &D = *B.dyn;
  if (!D.live) return;
  int64_t n = 0;
  for (int b = 0; b < D.nb; b++) {
    if (D.loc[b] != -1 || D.loc2[b] != -1) fail("left over", b);
    if (D.top[D.at[b]] != b) continue;
    n += D.cnt[b];
    for (int c = 0; c < 512; c++) {
      const uint16_t *f = D.first.p + (size_t)b * 512;
      for (int k = f[c], e = !D.cnt[b] ? k : c < 511 ? f[c + 1] : D.cnt[b]; k < e; k++) if (D.cell[D.id[D.start[b] + k]] != (uint32_t)b * 512 + c) fail("cell", D.id[D.start[b] + k]);
    }
  }
  if (n != lv) fail("vertices of the lattice", n);
  for (size_t i = 0; i < D.flag.n; i++) if (D.flag[i]) fail("flag", i);
  for (size_t i = 0; i < D.seen.n; i++) if (D.seen[i]) fail("place", i);
}
