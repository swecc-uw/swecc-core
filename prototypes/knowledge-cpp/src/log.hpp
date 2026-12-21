#pragma once

#include <chrono>
#include <format>
#include <iostream>
#include <sstream>
#include <string_view>

namespace knowledge {

// One line per call on stdout, written in one piece so threads do not interleave.
template <typename... Parts>
void log(std::string_view level, const Parts&... parts) {
    std::ostringstream line;
    auto now = std::chrono::floor<std::chrono::milliseconds>(std::chrono::system_clock::now());
    line << std::format("{:%FT%T}Z ", now) << level << ' ';
    (line << ... << parts);
    line << '\n';
    std::cout << line.str() << std::flush;
}

}  // namespace knowledge
