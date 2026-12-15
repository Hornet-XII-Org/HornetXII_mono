#pragma once

#include <string>

#include "hornet_can/protocol.hpp"

namespace hornet_can {

// Thin RAII wrapper around Linux SocketCAN (PF_CAN / CAN_RAW).
class SocketCan {
 public:
  SocketCan() = default;
  ~SocketCan();

  SocketCan(const SocketCan&) = delete;
  SocketCan& operator=(const SocketCan&) = delete;

  bool open(const std::string& interface_name, std::string& error_out);
  void close();
  bool is_open() const { return fd_ >= 0; }

  // Waits up to timeout_ms for a frame.
  // Returns: 1 = frame received, 0 = timeout, -1 = error (error_out set).
  int recv(CanFrame& out, int timeout_ms, std::string& error_out);

  // Sends a standard classic CAN frame.
  bool send(const CanFrame& frame, std::string& error_out);

 private:
  int fd_ = -1;
};

}  // namespace hornet_can
