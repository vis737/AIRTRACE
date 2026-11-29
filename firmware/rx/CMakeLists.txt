# AirTrace receiver: captures CSI and streams binary frames over UART0.
cmake_minimum_required(VERSION 3.16)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(airtrace_rx)
