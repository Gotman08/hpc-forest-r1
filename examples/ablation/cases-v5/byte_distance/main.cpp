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

    const auto n = in.get<std::uint32_t>(), m = in.get<std::uint32_t>();
    require(n <= 4096 && m <= 4096);
    std::vector<std::uint8_t> a(n), b(m);
    for (auto& v : a) v = in.get<std::uint8_t>();
    for (auto& v : b) v = in.get<std::uint8_t>();
    std::vector<std::vector<std::uint32_t>> d(n+1, std::vector<std::uint32_t>(m+1));
    for (std::uint32_t i = 0; i <= n; ++i) d[i][0] = i;
    for (std::uint32_t j = 0; j <= m; ++j) d[0][j] = j;
    for (std::uint32_t i = 1; i <= n; ++i)
        for (std::uint32_t j = 1; j <= m; ++j)
            d[i][j] = std::min({d[i-1][j]+1, d[i][j-1]+1, d[i-1][j-1] + (a[i-1] != b[j-1])});
    out.put(d[n][m]);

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
