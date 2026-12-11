// Modèle d'Ising 2D, Metropolis par balayage séquentiel, bords périodiques, un seul cœur.
// Générateur xorshift64* : chaque site consomme exactement un tirage, dans l'ordre ligne par ligne.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

namespace {

std::uint32_t mix(std::uint32_t t, std::uint32_t seed) {
    std::uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

class Random {
public:
    explicit Random(std::uint64_t seed) : state_(seed * 0x9E3779B97F4A7C15ull + 1) {}
    double uniform() {
        state_ ^= state_ >> 12;
        state_ ^= state_ << 25;
        state_ ^= state_ >> 27;
        return static_cast<double>((state_ * 0x2545F4914F6CDD1Dull) >> 11) * 0x1.0p-53;
    }
private:
    std::uint64_t state_;
};

class Lattice {
public:
    Lattice(int size, std::uint32_t seed) : size_(size), spins_(size, std::vector<int>(size)) {
        for (int i = 0; i < size; ++i)
            for (int j = 0; j < size; ++j)
                spins_[i][j] = (mix(static_cast<std::uint32_t>(i * size + j), seed) & 1u) ? 1 : -1;
    }
    int spin(int i, int j) const { return spins_[(i % size_ + size_) % size_][(j % size_ + size_) % size_]; }
    void flip(int i, int j) { spins_[i][j] = -spins_[i][j]; }
    int neighbours(int i, int j) const { return spin(i - 1, j) + spin(i + 1, j) + spin(i, j - 1) + spin(i, j + 1); }
    long long magnetization() const {
        long long total = 0;
        for (int i = 0; i < size_; ++i)
            for (int j = 0; j < size_; ++j) total += spin(i, j);
        return total;
    }
    long long energy() const {
        long long total = 0;
        for (int i = 0; i < size_; ++i)
            for (int j = 0; j < size_; ++j) total -= spin(i, j) * (spin(i + 1, j) + spin(i, j + 1));
        return total;
    }
    int size() const { return size_; }
private:
    int size_;
    std::vector<std::vector<int>> spins_;
};

bool parse(const char* text, long low, long high, long& value) {
    char* end = nullptr;
    value = std::strtol(text, &end, 10);
    return *text && !*end && value >= low && value <= high;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 5 || argc > 6) return 2;
    long size, sweeps, beta_milli, seed;
    if (!parse(argv[1], 2, 4096, size) || !parse(argv[2], 0, 10000, sweeps)
        || !parse(argv[3], 1, 2000, beta_milli) || !parse(argv[4], 0, 1000000, seed))
        return 2;
    const bool full = argc == 6 && std::string(argv[5]) == "full";
    if (argc == 6 && !full) return 2;
    const double beta = beta_milli / 1000.0;
    Lattice lattice(static_cast<int>(size), static_cast<std::uint32_t>(seed));
    Random random(static_cast<std::uint64_t>(seed));
    long long accepted = 0, lowest = lattice.energy(), magnetization_sum = 0;
    for (long sweep = 0; sweep < sweeps; ++sweep) {
        for (int i = 0; i < lattice.size(); ++i)
            for (int j = 0; j < lattice.size(); ++j) {
                const int delta = 2 * lattice.spin(i, j) * lattice.neighbours(i, j);
                const double draw = random.uniform();
                if (delta <= 0 || draw < std::exp(-beta * delta)) {
                    lattice.flip(i, j);
                    ++accepted;
                }
            }
        const long long e = lattice.energy();
        if (e < lowest) lowest = e;
        magnetization_sum += lattice.magnetization();
    }
    std::printf("{\"size\":%ld,\"sweeps\":%ld,\"accepted\":%lld,\"magnetization\":%lld,\"energy\":%lld,"
                "\"lowest_energy\":%lld,\"magnetization_sum\":%lld",
                size, sweeps, accepted, lattice.magnetization(), lattice.energy(), lowest, magnetization_sum);
    if (full) {
        std::printf(",\"spins\":\"");
        for (int i = 0; i < lattice.size(); ++i)
            for (int j = 0; j < lattice.size(); ++j) std::printf("%c", lattice.spin(i, j) > 0 ? '+' : '-');
        std::printf("\"");
    }
    std::printf("}\n");
    return 0;
}
