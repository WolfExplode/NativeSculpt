// NativeSculpt - GPL-3.0-or-later
// Drawing on Blender's OpenGL backend.
//
// Python's gpu module can neither update vertex buffers nor draw several at once. The shader and all
// drawing state still come from the gpu module; buffers, uploads and draw calls are made here, in
// the context Blender has current. New data goes through a persistently mapped ring, filled by all
// worker threads.
#pragma once
#include "common.h"

struct GLDevice {
  using Sync = void *;
  void(APIENTRY *getIntegerv)(unsigned, int *) = nullptr;
  unsigned(APIENTRY *getError)() = nullptr;
  HGLRC(WINAPI *context)() = nullptr;
  void(APIENTRY *createBuffers)(int, unsigned *) = nullptr;
  void(APIENTRY *deleteBuffers)(int, const unsigned *) = nullptr;
  void(APIENTRY *storage)(unsigned, intptr_t, const void *, unsigned) = nullptr;
  void *(APIENTRY *mapRange)(unsigned, intptr_t, intptr_t, unsigned) = nullptr;
  void(APIENTRY *copySub)(unsigned, unsigned, intptr_t, intptr_t, intptr_t) = nullptr;
  Sync(APIENTRY *fence)(unsigned, unsigned) = nullptr;
  unsigned(APIENTRY *waitSync)(Sync, unsigned, uint64_t) = nullptr;
  void(APIENTRY *deleteSync)(Sync) = nullptr;
  void(APIENTRY *createArrays)(int, unsigned *) = nullptr;
  void(APIENTRY *deleteArrays)(int, const unsigned *) = nullptr;
  void(APIENTRY *bindArray)(unsigned) = nullptr;
  void(APIENTRY *enableAttrib)(unsigned, unsigned) = nullptr;
  void(APIENTRY *disableAttrib)(unsigned, unsigned) = nullptr;
  void(APIENTRY *attribFormat)(unsigned, unsigned, int, unsigned, unsigned char, unsigned) = nullptr;
  void(APIENTRY *attribBinding)(unsigned, unsigned, unsigned) = nullptr;
  void(APIENTRY *arrayVbo)(unsigned, unsigned, unsigned, intptr_t, int) = nullptr;
  void(APIENTRY *arrayIbo)(unsigned, unsigned) = nullptr;
  void(APIENTRY *multiDraw)(unsigned, const int *, unsigned, const void *const *, int, const int *) = nullptr;

  void(APIENTRY *attrib4)(unsigned, float, float, float, float) = nullptr;
  void(APIENTRY *enable)(unsigned) = nullptr;
  void(APIENTRY *disable)(unsigned) = nullptr;

  static constexpr int SEGS = 6;
  static constexpr size_t SEG = (size_t)32 << 20;
  unsigned ring = 0;
  uint8_t *map = nullptr;
  Sync fences[SEGS]{};
  int seg = 0;
  size_t used = 0;
  bool ok = false;
  std::vector<unsigned> dead;  // buffers to delete once a context is current
  unsigned vao = 0;
  int oldVao = 0;

  bool init() {
    if (ok) return true;
    HMODULE gl = GetModuleHandleA("opengl32.dll");
    if (!gl) return false;
    auto wgl = (PROC(WINAPI *)(LPCSTR))GetProcAddress(gl, "wglGetProcAddress");
    context = (HGLRC(WINAPI *)())GetProcAddress(gl, "wglGetCurrentContext");
    if (!wgl || !context || !context()) return false;
    getIntegerv = (void(APIENTRY *)(unsigned, int *))GetProcAddress(gl, "glGetIntegerv");
    getError = (unsigned(APIENTRY *)())GetProcAddress(gl, "glGetError");
    enable = (void(APIENTRY *)(unsigned))GetProcAddress(gl, "glEnable");
    disable = (void(APIENTRY *)(unsigned))GetProcAddress(gl, "glDisable");
    if (!getIntegerv || !getError || !enable || !disable) return false;
    auto get = [&](auto &f, const char *n) {
      f = (std::remove_reference_t<decltype(f)>)(void *)wgl(n);
      return f != nullptr;
    };
    if (!(get(createBuffers, "glCreateBuffers") && get(deleteBuffers, "glDeleteBuffers") &&
          get(storage, "glNamedBufferStorage") && get(mapRange, "glMapNamedBufferRange") &&
          get(copySub, "glCopyNamedBufferSubData") && get(fence, "glFenceSync") && get(waitSync, "glClientWaitSync") &&
          get(deleteSync, "glDeleteSync") &&
          get(createArrays, "glCreateVertexArrays") && get(deleteArrays, "glDeleteVertexArrays") &&
          get(bindArray, "glBindVertexArray") && get(enableAttrib, "glEnableVertexArrayAttrib") &&
          get(disableAttrib, "glDisableVertexArrayAttrib") &&
          get(attribFormat, "glVertexArrayAttribFormat") && get(attribBinding, "glVertexArrayAttribBinding") &&
          get(arrayVbo, "glVertexArrayVertexBuffer") && get(arrayIbo, "glVertexArrayElementBuffer") &&
          get(attrib4, "glVertexAttrib4f") && get(multiDraw, "glMultiDrawElementsBaseVertex")))
      return false;
    unsigned flags = 0x0002 | 0x0040 | 0x0080;  // WRITE | PERSISTENT | COHERENT
    createBuffers(1, &ring);
    storage(ring, SEG * SEGS, nullptr, flags);
    map = (uint8_t *)mapRange(ring, 0, SEG * SEGS, flags);
    ok = map != nullptr;
    return ok;
  }
  // New buffer of fixed size, or 0 when graphics memory runs out.
  unsigned buffer(size_t bytes) {
    unsigned id = 0;
    while (getError()) {}
    createBuffers(1, &id);
    storage(id, (intptr_t)std::max<size_t>(bytes, 16), nullptr, 0);  // only written by copies: stays in graphics memory
    if (!getError()) return id;
    deleteBuffers(1, &id);
    return 0;
  }
  void bury() {
    if (!ok || dead.empty() || !context()) return;
    deleteBuffers((int)dead.size(), dead.data());
    dead.clear();
  }
  void advance() {
    fences[seg] = fence(0x9117, 0);
    seg = (seg + 1) % SEGS;
    used = 0;
    if (fences[seg]) {
      waitSync(fences[seg], 1, 1000000000ull);
      deleteSync(fences[seg]);
      fences[seg] = nullptr;
    }
  }
  // Uploads n pieces; fill(i, p) writes piece i, which goes to offset at[i] of buffer ids[i].
  template <class F> void upload(int n, const unsigned *ids, const size_t *at, const size_t *bytes, F &&fill) {
    std::vector<size_t> src(n);
    for (int a = 0; a < n;) {
      if (bytes[a] > SEG) {  // only possible for a pile of loose vertices
        Buf<uint8_t> t(bytes[a]);
        fill(a, (float *)t.p);
        for (size_t o = 0; o < bytes[a]; o += SEG) {
          size_t k = std::min(SEG, bytes[a] - o);
          advance();
          std::memcpy(map + seg * SEG, t.p + o, k);
          copySub(ring, ids[a], (intptr_t)(seg * SEG), (intptr_t)(at[a] + o), (intptr_t)k);
          used = SEG;
        }
        a++;
        continue;
      }
      if (used + bytes[a] > SEG) advance();
      int b = a;
      size_t u = used;
      while (b < n && u + bytes[b] <= SEG) { src[b] = seg * SEG + u; u += (bytes[b] + 15) & ~(size_t)15; b++; }
      pfor(b - a, 1, [&](int i) { fill(a + i, (float *)(map + src[a + i])); });
      for (int i = a; i < b; i++) copySub(ring, ids[i], (intptr_t)src[i], (intptr_t)at[i], (intptr_t)bytes[i]);
      used = std::min(u, SEG);
      a = b;
    }
  }
  // Vertex arrays are not shared between Blender's contexts, so one is made per redraw.
  void beginDraw() {
    getIntegerv(0x85B5, &oldVao);
    createArrays(1, &vao);
    enableAttrib(vao, 0);
    attribFormat(vao, 0, 4, 0x1406, 0, 0);
    attribBinding(vao, 0, 0);
    bindArray(vao);
  }
  void draw(unsigned vbo, unsigned ibo, bool wide, int n, const int *count, const void *const *start, const int *base) {
    arrayVbo(vao, 0, vbo, 0, 16);
    arrayIbo(vao, ibo);
    multiDraw(0x0004, count, wide ? 0x1405 : 0x1403, start, n, base);
  }
  // Room for a small index buffer that is used once, in the ring itself. bytes: at most SEG.
  size_t room(size_t bytes) {
    if (used + bytes > SEG) advance();
    size_t at = seg * SEG + used;
    used += (bytes + 15) & ~(size_t)15;
    return at;
  }
  // Lines from 32 bit indices in the ring. value: attribute 1 of all their vertices.
  void lines(unsigned vbo, float value, int n, const int *count, const void *const *start, const int *base) {
    arrayVbo(vao, 0, vbo, 0, 16);
    arrayIbo(vao, ring);
    attrib4(1, value, 0, 0, 1);
    multiDraw(0x0001, count, 0x1405, start, n, base);
  }
  // Colors for the next draws, attribute 1.
  void colors(unsigned vbo) {
    if (!vbo) return disableAttrib(vao, 1);  // no memory for them: the default is no group
    enableAttrib(vao, 1);
    attribFormat(vao, 1, 4, 0x1401, 1, 0);
    attribBinding(vao, 1, 1);
    arrayVbo(vao, 1, vbo, 0, 4);
  }
  void endDraw() {
    bindArray((unsigned)oldVao);
    deleteArrays(1, &vao);
  }
  // Only valid with a current context; otherwise the driver frees it with the context.
  void release() {
    if (ok && ring && context()) deleteBuffers(1, &ring);
    *this = GLDevice();
  }
};
