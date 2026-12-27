// NativeSculpt - GPL-3.0-or-later
#pragma once
#define _CRT_SECURE_NO_WARNINGS
#include <algorithm>
#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <iterator>
#include <mutex>
#include <new>
#include <string>
#include <thread>
#include <vector>
#include <immintrin.h>
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#undef near
#undef far

// Bytes of memory that nothing uses.
static int64_t freeMemory() {
  MEMORYSTATUSEX m;
  m.dwLength = sizeof(m);
  return GlobalMemoryStatusEx(&m) ? (int64_t)std::min(m.ullAvailPhys, m.ullAvailPageFile) : 0;
}

struct V3 {
  float x, y, z;
};
inline V3 operator+(V3 a, V3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
inline V3 operator-(V3 a, V3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
inline V3 operator*(V3 a, float s) { return {a.x * s, a.y * s, a.z * s}; }
inline V3 &operator+=(V3 &a, V3 b) { a.x += b.x; a.y += b.y; a.z += b.z; return a; }
inline float dot(V3 a, V3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline V3 cross(V3 a, V3 b) {
  return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}
inline float len2(V3 a) { return dot(a, a); }
inline float len(V3 a) { return std::sqrt(len2(a)); }
inline V3 norm(V3 a, V3 fallback = {0, 0, 1}) {
  float l2 = len2(a);
  if (!(l2 > 1e-37f)) return fallback;
  return a * (1.0f / std::sqrt(l2));
}

// load3 reads one float past the vector: only for elements of a Buf.
inline __m128 load3(const V3 &a) { return _mm_loadu_ps(&a.x); }
inline __m128 set3(V3 a) { return _mm_set_ps(0, a.z, a.y, a.x); }
inline V3 get3(__m128 a) {
  alignas(16) float f[4];
  _mm_store_ps(f, a);
  return {f[0], f[1], f[2]};
}

// Uninitialized heap array: large std::vector buffers would be zeroed serially.
// Memory for the per-chunk buffers of undo steps and layers. A whole-mesh stroke on a dense mesh makes
// and drops tens of thousands of blocks of ~100 KB; the system heap gives each one back to Windows on
// its own, which takes seconds. Here they come from 16 MB slabs, and emptied slabs are used again.
class Blocks {
  struct Slab {
    Slab *prev = nullptr, *next = nullptr;  // among the slabs of its class that have room
    char *base = nullptr;
    void *freed = nullptr;  // blocks given back, linked through their first bytes
    int cls = 0, live = 0, carved = 0;
  };
  struct Class {
    std::mutex m;
    Slab *room = nullptr;
  };
  static constexpr size_t SLAB = 16 << 20, LOW = 8 << 10, HIGH = 1 << 20, KEEP = 2048ull << 20;
  static constexpr int STEPS = 8, CLASSES = 7 * STEPS + 1;  // 8 sizes from each power of two to the next
  static constexpr size_t HEAD = 16;                        // before each buffer: its slab, or null
  Class cls[CLASSES];
  std::mutex em;
  std::vector<Slab *> empty;

  static size_t blockSize(int c) { return (LOW + LOW / STEPS * (c % STEPS)) << (c / STEPS); }
  static int classOf(size_t b) {
    int o = 0;
    while ((LOW << (o + 1)) <= b) o++;
    size_t step = (LOW << o) / STEPS;
    return o * STEPS + (int)((b - (LOW << o) + step - 1) / step);
  }
  static void link(Class &k, Slab *s) {
    s->prev = nullptr;
    s->next = k.room;
    if (k.room) k.room->prev = s;
    k.room = s;
  }
  static void unlink(Class &k, Slab *s) {
    (s->prev ? s->prev->next : k.room) = s->next;
    if (s->next) s->next->prev = s->prev;
    s->prev = s->next = nullptr;
  }
  static void drop(Slab *s) {
    VirtualFree(s->base, 0, MEM_RELEASE);
    delete s;
  }
  Slab *newSlab() {
    {
      std::lock_guard<std::mutex> g(em);
      if (!empty.empty()) {
        Slab *s = empty.back();
        empty.pop_back();
        return s;
      }
    }
    char *b = (char *)VirtualAlloc(nullptr, SLAB, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    if (!b) return nullptr;
    Slab *s = new (std::nothrow) Slab;
    if (!s) VirtualFree(b, 0, MEM_RELEASE);
    else s->base = b;
    return s;
  }
  static void *mark(void *b, Slab *s) {
    *(Slab **)b = s;
    return (char *)b + HEAD;
  }

public:
  // Null when out of memory.
  void *get(size_t bytes, bool zero) {
    size_t b = bytes + HEAD;
    if (b < LOW || b > HIGH) {
      void *m = zero ? std::calloc(b, 1) : std::malloc(b);
      return m ? mark(m, nullptr) : nullptr;
    }
    int c = classOf(b);
    size_t size = blockSize(c);
    void *r;
    Slab *s;
    {
      std::lock_guard<std::mutex> g(cls[c].m);
      s = cls[c].room;
      if (!s) {
        if (!(s = newSlab())) return nullptr;
        s->cls = c;
        s->live = s->carved = 0;
        s->freed = nullptr;
        link(cls[c], s);
      }
      if (s->freed) {
        r = s->freed;
        s->freed = *(void **)r;
      } else r = s->base + size * s->carved++;
      s->live++;
      if (!s->freed && size * (s->carved + 1) > SLAB) unlink(cls[c], s);
    }
    r = mark(r, s);
    if (zero) std::memset(r, 0, bytes);
    return r;
  }
  void put(void *p) noexcept {
    if (!p) return;
    void *b = (char *)p - HEAD;
    Slab *s = *(Slab **)b;
    if (!s) return std::free(b);
    Class &k = cls[s->cls];
    {
      std::lock_guard<std::mutex> g(k.m);
      bool full = !s->freed && blockSize(s->cls) * (s->carved + 1) > SLAB;
      *(void **)b = s->freed;
      s->freed = b;
      if (full) link(k, s);
      if (--s->live) return;
      unlink(k, s);
    }
    {
      std::lock_guard<std::mutex> g(em);
      if (empty.size() < KEEP / SLAB && empty.size() < empty.capacity()) return empty.push_back(s);
    }
    drop(s);
  }
  // Give the unused slabs back to Windows.
  void trim() {
    std::vector<Slab *> d;
    d.reserve(KEEP / SLAB);
    {
      std::lock_guard<std::mutex> g(em);
      d.swap(empty);
    }
    for (Slab *s : d) drop(s);
  }
  Blocks() { empty.reserve(KEEP / SLAB); }
};
inline Blocks &blocks() {
  static Blocks *b = new Blocks;  // never destroyed: buffers may outlive it at exit
  return *b;
}

template <class T> struct Buf {
  T *p = nullptr;
  size_t n = 0, cap = 0;  // cap: how many there is room for
  Buf() = default;
  explicit Buf(size_t c) { alloc(c); }
  Buf(const Buf &) = delete;
  Buf &operator=(const Buf &) = delete;
  Buf(Buf &&o) noexcept : p(o.p), n(o.n), cap(o.cap) { o.p = nullptr; o.n = o.cap = 0; }
  Buf &operator=(Buf &&o) noexcept {
    std::swap(p, o.p);
    std::swap(n, o.n);
    std::swap(cap, o.cap);
    return *this;
  }
  ~Buf() { blocks().put(p); }
  static constexpr size_t PAD = 16;  // so the last element can be read as a whole SIMD register
  // spare: room to grow into. It takes no memory until it is used.
  void alloc(size_t c, size_t spare = 0) { get(c, spare, false); }
  void zalloc(size_t c, size_t spare = 0) { get(c, spare, true); }
  void get(size_t c, size_t spare, bool zero) {
    blocks().put(p);
    p = nullptr;
    n = cap = 0;
    if (c) {
      p = (T *)blocks().get((c + spare) * sizeof(T) + PAD, zero);
      if (!p) throw std::bad_alloc();
      cap = c + spare;
    }
    n = c;
  }
  void clear() { blocks().put(p); p = nullptr; n = cap = 0; }
  // Change the size and keep what is there. What is added has no value yet.
  void grow(size_t c);
  bool empty() const { return n == 0; }
  size_t size() const { return n; }
  size_t bytes() const { return n * sizeof(T); }
  T &operator[](size_t i) { return p[i]; }
  const T &operator[](size_t i) const { return p[i]; }
};

class Pool {
  std::vector<std::thread> threads;
  std::mutex m;
  std::condition_variable cv;
  // Current job: number << 17 | open << 16 | workers inside it. A worker that wakes up after the
  // work is gone finds the job closed, so run() never waits for threads that did not take part.
  static constexpr uint64_t OPEN = 1 << 16, INSIDE = OPEN - 1;
  std::atomic<uint64_t> job{0};
  std::atomic<int> next{0};
  std::atomic<bool> quit{false};
  int count = 0, grain = 1;
  void (*fn)(void *, int) = nullptr;
  void *ctx = nullptr;
  bool busy = false;
  int asleep = 0;  // guarded by m

  void work() {
    for (;;) {
      int i = next.fetch_add(grain);
      if (i >= count) break;
      int e = std::min(count, i + grain);
      for (; i < e; i++) fn(ctx, i);
    }
  }

public:
  Pool() {
    int n = std::max(1, (int)std::thread::hardware_concurrency() - 2);
    if (const char *t = std::getenv("NS_THREADS")) n = std::max(1, std::atoi(t));  // tests that run side by side
    n = std::min(n, 32);
    for (int t = 0; t < n - 1; t++)
      threads.emplace_back([this] {
        uint64_t seen = 0;
        auto news = [&] { return job.load(std::memory_order_acquire) >> 17 != seen; };
        for (;;) {
          // Spin briefly: consecutive stages of one dab arrive microseconds apart.
          for (int s = 0; s < 2000 && !news() && !quit; s++) _mm_pause();
          if (!news()) {
            std::unique_lock<std::mutex> l(m);
            asleep++;
            cv.wait(l, [&] { return quit || news(); });
            asleep--;
          }
          if (quit) return;
          uint64_t j = job.load();
          while ((j & OPEN) && !job.compare_exchange_weak(j, j + 1)) {}
          seen = j >> 17;
          if (!(j & OPEN)) continue;
          work();
          job.fetch_sub(1);
        }
      });
  }
  ~Pool() {
    {
      std::lock_guard<std::mutex> l(m);
      quit = true;
    }
    cv.notify_all();
    for (auto &t : threads) t.join();
  }
  // Task functions must not throw.
  template <class F> void run(int n, int g, F &&f) {
    if (n <= 0) return;
    if (busy || n <= g || threads.empty()) {
      for (int i = 0; i < n; i++) f(i);
      return;
    }
    busy = true;
    int wake, tasks = (n + g - 1) / g - 1;  // this thread takes one itself
    {
      std::lock_guard<std::mutex> l(m);
      fn = [](void *c, int i) { (*(std::remove_reference_t<F> *)c)(i); };
      ctx = (void *)&f;
      count = n;
      grain = g;
      next = 0;
      job = ((job.load() >> 17) + 1) << 17 | OPEN;
      wake = asleep;
    }
    if (tasks >= wake) { if (wake) cv.notify_all(); }
    else for (int i = 0; i < tasks; i++) cv.notify_one();
    work();
    job.fetch_and(~OPEN);
    while (job.load(std::memory_order_acquire) & INSIDE) _mm_pause();
    busy = false;
  }
};
extern Pool *g_pool;
template <class F> inline void pfor(int n, int grain, F &&f) { g_pool->run(n, grain, f); }
// Parallel over [0,n) in blocks: f(begin,end)
template <class F> inline void pblocks(int64_t n, int64_t block, F &&f) {
  int nb = (int)((n + block - 1) / block);
  pfor(nb, 1, [&](int b) { f(b * block, std::min(n, (b + 1) * block)); });
}
inline void pcopy(void *d, const void *s, size_t bytes) {
  pblocks((int64_t)bytes, 1 << 21, [&](int64_t a, int64_t b) { std::memcpy((char *)d + a, (const char *)s + a, b - a); });
}
template <class T> void Buf<T>::grow(size_t c) {
  if (c <= cap) { n = c; return; }
  Buf<T> b;
  b.alloc(c, c / 8 + 1024);
  if (n) pcopy(b.p, p, bytes());
  *this = std::move(b);
}
