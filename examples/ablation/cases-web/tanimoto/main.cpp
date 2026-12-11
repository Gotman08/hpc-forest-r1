#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

// Recherche des k molécules les plus proches de chaque requête par similarité de Tanimoto
// sur des empreintes de 2048 bits. Les empreintes viennent d'un hachage 32 bits. Un seul cœur.
static std::uint32_t mix(std::uint32_t t, std::uint32_t seed) {
    std::uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

const int WORDS = 32;  // 2048 bits.

static std::uint64_t random_word(std::uint32_t t, int k, std::uint32_t seed) {
    return (static_cast<std::uint64_t>(mix(6 * t + 2 * k, seed)) << 32) | mix(6 * t + 2 * k + 1, seed);
}

// Une empreinte a l'une de quatre densités : 1/8, 1/4, 1/2 ou 3/4 de bits à un.
static void fingerprint(std::uint32_t f, std::uint32_t seed, std::uint64_t* out) {
    const std::uint32_t density = mix(f, seed ^ 0x5BD1E995u) % 4;
    for (int w = 0; w < WORDS; ++w) {
        const std::uint32_t t = f * WORDS + w;
        const std::uint64_t r0 = random_word(t, 0, seed), r1 = random_word(t, 1, seed),
                            r2 = random_word(t, 2, seed);
        out[w] = density == 0 ? (r0 & r1 & r2) : density == 1 ? (r0 & r1) : density == 2 ? r0 : (r0 | r1);
    }
}

static int bits_in_byte(unsigned v) {
    int count = 0;
    for (int b = 0; b < 8; ++b) count += (v >> b) & 1u;
    return count;
}

struct Hit { std::uint32_t index; int common, joined; };

// a est plus proche que b : similarité common / joined plus grande, puis indice plus petit.
// Deux empreintes vides ont une similarité de 1.
static bool closer(const Hit& a, const Hit& b) {
    const std::int64_t an = a.joined ? a.common : 1, ad = a.joined ? a.joined : 1;
    const std::int64_t bn = b.joined ? b.common : 1, bd = b.joined ? b.joined : 1;
    if (an * bd != bn * ad) return an * bd > bn * ad;
    return a.index < b.index;
}

static int number(const char* text, long low, long high, long* value) {
    char* end;
    if (!*text) return 0;
    *value = std::strtol(text, &end, 10);
    return *end == 0 && *value >= low && *value <= high;
}

int main(int argc, char** argv) {
    long n, q, k, seed;
    if (argc < 5 || argc > 6) return 2;
    if (!number(argv[1], 1, 65536, &n) || !number(argv[2], 1, 1024, &q) || !number(argv[3], 1, 64, &k)
        || !number(argv[4], 0, 1000000, &seed) || k > n) return 2;
    const bool full = argc == 6 && std::strcmp(argv[5], "full") == 0;
    if (argc == 6 && !full) return 2;
    int table[256];
    for (unsigned v = 0; v < 256; ++v) table[v] = bits_in_byte(v);
    std::vector<std::uint64_t> base(static_cast<std::size_t>(n) * WORDS), query(static_cast<std::size_t>(q) * WORDS);
    for (long i = 0; i < n; ++i) fingerprint(static_cast<std::uint32_t>(i), static_cast<std::uint32_t>(seed), &base[i * WORDS]);
    for (long j = 0; j < q; ++j) fingerprint(static_cast<std::uint32_t>(n + j), static_cast<std::uint32_t>(seed), &query[j * WORDS]);
    std::uint64_t checksum = 0;
    std::vector<std::vector<Hit>> best(q);
    for (long j = 0; j < q; ++j) {
        std::vector<Hit> hits;
        for (long i = 0; i < n; ++i) {
            int common = 0, joined = 0;
            for (int w = 0; w < WORDS; ++w) {
                const std::uint64_t a = query[j * WORDS + w], b = base[i * WORDS + w];
                for (int byte = 0; byte < 8; ++byte) {
                    common += table[((a & b) >> (8 * byte)) & 0xFF];
                    joined += table[((a | b) >> (8 * byte)) & 0xFF];
                }
            }
            hits.push_back(Hit{static_cast<std::uint32_t>(i), common, joined});
        }
        std::sort(hits.begin(), hits.end(), closer);
        hits.resize(k);
        for (long r = 0; r < k; ++r)
            checksum += static_cast<std::uint64_t>(j * k + r + 1)
                        * (4096u * (static_cast<std::uint64_t>(hits[r].index) + 1) + static_cast<std::uint64_t>(hits[r].common));
        best[j] = hits;
    }
    std::printf("{\"n\":%ld,\"q\":%ld,\"k\":%ld,\"checksum\":%llu", n, q, k, static_cast<unsigned long long>(checksum));
    if (full) {
        std::printf(",\"top\":[");
        for (long j = 0; j < q; ++j) {
            std::printf("%s[", j ? "," : "");
            for (long r = 0; r < k; ++r)
                std::printf("%s[%u,%d,%d]", r ? "," : "", best[j][r].index, best[j][r].common, best[j][r].joined);
            std::printf("]");
        }
        std::printf("]");
    }
    std::printf("}\n");
    return 0;
}
