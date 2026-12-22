// NativeSculpt - GPL-3.0-or-later
#pragma once
#include <algorithm>
#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <mutex>
#include <new>
#include <string>
#include <thread>
#include <vector>
#include <immintrin.h>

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

// Uninitialized heap array: large std::vector buffers would be zeroed serially.
template <class T> struct Buf {
  T *p = nullptr;
  size_t n = 0;
  Buf() = default;
  explicit Buf(size_t c) { alloc(c); }
  Buf(const Buf &) = delete;
  Buf &operator=(const Buf &) = delete;
  Buf(Buf &&o) noexcept : p(o.p), n(o.n) { o.p = nullptr; o.n = 0; }
  Buf &operator=(Buf &&o) noexcept {
    std::swap(p, o.p);
    std::swap(n, o.n);
    return *this;
  }
  ~Buf() { std::free(p); }
  void alloc(size_t c) {
    std::free(p);
    p = nullptr;
    n = 0;
    if (c) {
      p = (T *)std::malloc(c * sizeof(T));
      if (!p) throw std::bad_alloc();
    }
    n = c;
  }
  void zalloc(size_t c) {
    std::free(p);
    p = nullptr;
    n = 0;
    if (c) {
      p = (T *)std::calloc(c, sizeof(T));
      if (!p) throw std::bad_alloc();
    }
    n = c;
  }
  void clear() { std::free(p); p = nullptr; n = 0; }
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
            cv.wait(l, [&] { return quit || news(); });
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
    {
      std::lock_guard<std::mutex> l(m);
      fn = [](void *c, int i) { (*(std::remove_reference_t<F> *)c)(i); };
      ctx = (void *)&f;
      count = n;
      grain = g;
      next = 0;
      job = ((job.load() >> 17) + 1) << 17 | OPEN;
    }
    cv.notify_all();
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
