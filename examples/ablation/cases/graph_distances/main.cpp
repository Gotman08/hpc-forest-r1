#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <iterator>
#include <limits>
#include <stdexcept>
#include <utility>
#include <vector>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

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
void solve(Reader& in, Writer& out) {

    const auto n = in.get<std::uint32_t>(), m = in.get<std::uint32_t>(), s = in.get<std::uint32_t>();
    require(n >= 1 && n <= 2048 && m <= 262144 && s < n);
    std::vector<std::vector<std::pair<std::uint32_t, std::uint32_t>>> adj(n);
    for (std::uint32_t i = 0; i < m; ++i) {
        auto u = in.get<std::uint32_t>(), v = in.get<std::uint32_t>(), w = in.get<std::uint32_t>();
        require(u < n && v < n); adj[u].push_back({v,w});
    }
    const std::uint64_t inf = std::numeric_limits<std::uint64_t>::max() / 4;
    std::vector<std::uint64_t> d(n, inf); std::vector<bool> used(n, false); d[s] = 0;
    for (std::uint32_t step = 0; step < n; ++step) {
        std::uint32_t u = n;
        for (std::uint32_t v = 0; v < n; ++v)
            if (!used[v] && (u == n || d[v] < d[u])) u = v;
        if (u == n || d[u] == inf) break;
        used[u] = true;
        for (auto edge : adj[u]) if (d[u] + edge.second < d[edge.first]) d[edge.first] = d[u] + edge.second;
    }
    out.put(n); for (auto v : d) out.put(v);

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
