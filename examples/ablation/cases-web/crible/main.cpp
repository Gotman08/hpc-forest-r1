#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <vector>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

// Nombres premiers d'un intervalle [lo, hi] : crible d'Ératosthène sur l'intervalle,
// avec les premiers jusqu'à la racine de hi. Un seul cœur.
struct Reader {
    std::vector<char> data;
    std::size_t at = 0;
    template<class T> T get() {
        if (at > data.size() || sizeof(T) > data.size() - at) throw std::runtime_error("input");
        T v; std::memcpy(&v, data.data() + at, sizeof(T)); at += sizeof(T); return v;
    }
};
struct Writer {
    std::vector<char> data;
    template<class T> void put(T v) {
        const char* p = reinterpret_cast<const char*>(&v);
        data.insert(data.end(), p, p + sizeof(T));
    }
};
void require(bool v) { if (!v) throw std::runtime_error("input"); }

std::uint64_t root(std::uint64_t v) {
    std::uint64_t r = static_cast<std::uint64_t>(std::sqrt(static_cast<double>(v)));
    while (r * r > v) --r;
    while ((r + 1) * (r + 1) <= v) ++r;
    return r;
}

std::vector<std::uint64_t> small_primes(std::uint64_t limit) {
    std::vector<bool> composite(limit + 1, false);
    std::vector<std::uint64_t> primes;
    for (std::uint64_t p = 2; p <= limit; ++p) {
        if (composite[p]) continue;
        primes.push_back(p);
        for (std::uint64_t q = p * p; q <= limit; q += p) composite[q] = true;
    }
    return primes;
}

void solve(Reader& in, Writer& out) {
    const auto lo = in.get<std::uint64_t>(), hi = in.get<std::uint64_t>();
    require(lo >= 2 && lo <= hi && hi <= 1000000000000ULL && hi - lo < (1ULL << 24));
    const std::vector<std::uint64_t> primes = small_primes(root(hi));
    std::vector<bool> composite(hi - lo + 1, false);
    for (std::uint64_t p : primes) {
        std::uint64_t start = (lo + p - 1) / p * p;
        if (start < p * p) start = p * p;
        for (std::uint64_t q = start; q <= hi; q += p) composite[q - lo] = true;
    }
    std::uint64_t count = 0, gap = 0, sum = 0, last = 0;
    for (std::uint64_t v = lo; v <= hi; ++v) {
        if (composite[v - lo]) continue;
        ++count;
        sum += v;
        if (last != 0 && v - last > gap) gap = v - last;
        last = v;
    }
    out.put(count); out.put(gap); out.put(sum);
}

int main(int argc, char**) {
    if (argc != 1) return 2;
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY); _setmode(_fileno(stdout), _O_BINARY);
#endif
    std::ios::sync_with_stdio(false); std::cin.tie(nullptr);
    try {
        Reader in{std::vector<char>(std::istreambuf_iterator<char>(std::cin), {})};
        Writer out;
        const auto count = in.get<std::uint32_t>(); require(count <= 64);
        out.put(count);
        for (std::uint32_t i = 0; i < count; ++i) solve(in, out);
        require(in.at == in.data.size());
        std::cout.write(out.data.data(), static_cast<std::streamsize>(out.data.size()));
        return std::cout ? 0 : 2;
    } catch (...) { return 2; }
}
