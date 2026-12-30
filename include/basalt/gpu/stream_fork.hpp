#pragma once
// include/basalt/gpu/stream_fork.hpp - Krater: whether work forked to a second stream runs beside the first.
#include <cstdlib>

namespace basalt::gpu {
/// HIP on Windows never runs two launches at once, and a captured graph with forks costs 9 to 23 us a launch instead of
/// about one: there a window is one chain. BASALT_KRATER_FORK=1 forks all the same (for a comparison).
inline bool stream_forks_pay() {
#if defined(BASALT_BACKEND_HIP)
    static const bool on = [] {
        if (const char* e = std::getenv("BASALT_KRATER_FORK")) return e[0] != '0';
#if defined(_WIN32)
        return false;
#else
        return true;
#endif
    }();
    return on;
#else
    return true;
#endif
}
}  // namespace basalt::gpu
