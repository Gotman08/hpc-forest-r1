// Témoin de plancher pour crible : crible segmenté sur les impairs, segments de 128 Kio,
// premiers de base calculés une fois. Même entrée et même sortie que la référence.
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <iterator>
#include <vector>
static std::vector<std::uint32_t> base_primes(std::uint32_t limit) {
    std::vector<char> c(limit + 1, 0); std::vector<std::uint32_t> p;
    for (std::uint32_t i = 2; i <= limit; ++i) { if (c[i]) continue; p.push_back(i);
        for (std::uint64_t j = (std::uint64_t)i * i; j <= limit; j += i) c[j] = 1; }
    return p;
}
int main(int argc, char**) {
    if (argc != 1) return 2;
    std::ios::sync_with_stdio(false);
    std::vector<char> d((std::istreambuf_iterator<char>(std::cin)), {});
    std::size_t at = 0; bool bad = false;
    auto get = [&](auto& v) { if (d.size() - at < sizeof v || at > d.size()) { bad = true; return; } std::memcpy(&v, d.data() + at, sizeof v); at += sizeof v; };
    std::uint32_t count = 0; get(count); if (bad || count > 64) return 2;
    std::vector<std::uint64_t> lo(count), hi(count);
    for (std::uint32_t q = 0; q < count; ++q) { get(lo[q]); get(hi[q]);
        if (bad || lo[q] < 2 || lo[q] > hi[q] || hi[q] > 1000000000000ULL || hi[q] - lo[q] >= (1ULL << 24)) return 2; }
    if (at != d.size()) return 2;
    const std::vector<std::uint32_t> primes = base_primes(1000000);
    std::vector<char> out; auto put = [&](auto v) { const char* p = (const char*)&v; out.insert(out.end(), p, p + sizeof v); };
    put(count);
    const std::uint64_t SEG = 1 << 17;  // impairs par segment
    std::vector<unsigned char> seg(SEG);
    for (std::uint32_t q = 0; q < count; ++q) {
        std::uint64_t L = lo[q], H = hi[q], n = 0, gap = 0, sum = 0, last = 0;
        if (L <= 2 && H >= 2) { n = 1; sum = 2; last = 2; }
        std::uint64_t first = L | 1; if (first < 3) first = 3;
        const std::uint64_t r = (std::uint64_t)std::sqrt((double)H) + 1;
        for (std::uint64_t s = first; s <= H; s += 2 * SEG) {
            const std::uint64_t e = std::min(H, s + 2 * SEG - 1), len = (e - s) / 2 + 1;
            std::memset(seg.data(), 1, len);
            for (std::uint32_t p : primes) {
                if (p == 2) continue; if ((std::uint64_t)p > r) break;
                std::uint64_t st = (std::uint64_t)p * p;
                if (st > e) break;
                if (st < s) { st = (s + p - 1) / p * p; if (!(st & 1)) st += p; }
                for (std::uint64_t k = (st - s) / 2; k < len; k += p) seg[k] = 0;
            }
            for (std::uint64_t k = 0; k < len; ++k) if (seg[k]) { const std::uint64_t v = s + 2 * k;
                ++n; sum += v; if (last && v - last > gap) gap = v - last; last = v; }
        }
        put(n); put(gap); put(sum);
    }
    std::cout.write(out.data(), out.size());
    return 0;
}
