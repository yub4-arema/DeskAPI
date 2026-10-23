#include <Arduino.h>
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include "esp_adc/adc_continuous.h"
#include "soc/soc_caps.h"

#ifndef SENSOR_ID
#error "Define SENSOR_ID=0..3"
#endif
static_assert(SENSOR_ID >= 0 && SENSOR_ID < 4, "Invalid SENSOR_ID");
#if defined(TRANSPORT_SERIAL) == defined(TRANSPORT_BLE)
#error "Select exactly one transport"
#endif

// Classic ESP32 ADC1 channel 6 = GPIO34. No ADC2 / WiFi conflict.
constexpr adc_channel_t ADC_CHANNEL = ADC_CHANNEL_6;
// ESP32 DMA minimum is 20 kHz. Decimate 40 kHz to effective 8 kHz,
// retaining each five-sample block's largest deviation so peaks survive.
constexpr uint32_t DMA_HZ = 40000;
constexpr uint32_t SAMPLE_HZ = 8000;
constexpr uint32_t DECIMATION = DMA_HZ / SAMPLE_HZ;
constexpr uint32_t WINDOW_SAMPLES = SAMPLE_HZ * 20 / 1000;
constexpr uint32_t REFRACTORY_SAMPLES = SAMPLE_HZ * 80 / 1000;
constexpr uint32_t ENERGY_SCALE = 256;
adc_continuous_handle_t adc = nullptr;
uint16_t threshold = 80, sequence = 0;
float baseline = 2048.f;
bool baselineReady = false, measuring = false, debugWave = false;
uint16_t peak = 0;
uint64_t energy = 0;
uint32_t remaining = 0, refractory = 0, triggerMs = 0;
uint64_t sampleNumber = 0;
uint32_t adcStartMs = 0, lastHello = 0;

void hello() {
#ifdef TRANSPORT_SERIAL
  Serial.printf("HELLO,%u\n", SENSOR_ID);
#endif
#ifdef TRANSPORT_BLE
  // TODO Phase 2: advertise DeskTap-<id> and a custom Notify UUID.
#endif
}

void emitTap() {
  const uint16_t scaledEnergy = static_cast<uint16_t>(
      std::min<uint64_t>(energy / ENERGY_SCALE, 65535));
#ifdef TRANSPORT_SERIAL
  Serial.printf("T,%u,%u,%lu,%u,%u\n", SENSOR_ID, sequence,
                static_cast<unsigned long>(triggerMs), peak, scaledEnergy);
#endif
#ifdef TRANSPORT_BLE
  // TODO Phase 2: notify 12 LE bytes:
  // u8 id, u8 flags, u16 seq, u32 t_local_ms, u16 peak, u16 energy.
  (void)scaledEnergy;
#endif
  ++sequence; // uint16 wrap is part of the protocol.
}

void processSample(uint16_t raw) {
  ++sampleNumber;
  if (!baselineReady) {
    baseline = raw;
    baselineReady = true;
  }
  const auto x = static_cast<uint16_t>(std::abs(static_cast<float>(raw) - baseline));
  // 500 Hz debug output fits 115200 baud. Never print all 8k samples/sec.
  if (debugWave && sampleNumber % 16 == 0) Serial.printf("S,%u\n", raw);
  if (refractory) {
    --refractory;
    return;
  }
  if (!measuring && x > threshold) {
    measuring = true;
    peak = 0;
    energy = 0;
    remaining = WINDOW_SAMPLES;
    triggerMs = adcStartMs + static_cast<uint32_t>(sampleNumber * 1000 / SAMPLE_HZ);
  }
  if (measuring) {
    peak = std::max(peak, x);
    energy += static_cast<uint64_t>(x) * x;
    if (--remaining == 0) {
      emitTap();
      measuring = false;
      refractory = REFRACTORY_SAMPLES;
    }
  } else {
    baseline += .001f * (raw - baseline); // Follow drift only in quiet periods.
  }
}

void commands() {
  static char buffer[48];
  static size_t size = 0;
  static bool overflow = false;
  while (Serial.available()) {
    const char c = static_cast<char>(Serial.read());
    if (c == '\r') continue;
    if (c == '\n') {
      buffer[size] = '\0';
      if (!overflow && strncmp(buffer, "TH,", 3) == 0) {
        char *end = nullptr;
        const long value = strtol(buffer + 3, &end, 10);
        if (end != buffer + 3 && *end == '\0' && value > 0 && value <= 4095) {
          threshold = static_cast<uint16_t>(value);
          Serial.printf("OK,TH,%u\n", threshold);
        } else Serial.println("ERR,TH");
      } else if (!overflow && strcmp(buffer, "DEBUG,1") == 0) debugWave = true;
      else if (!overflow && strcmp(buffer, "DEBUG,0") == 0) debugWave = false;
      else Serial.println("ERR,COMMAND");
      size = 0;
      overflow = false;
    } else if (size < sizeof(buffer) - 1) buffer[size++] = c;
    else overflow = true;
  }
}

void setup() {
  Serial.begin(115200);
  hello();
  lastHello = millis();
  adc_continuous_handle_cfg_t handleConfig = {};
  handleConfig.max_store_buf_size = 8192;
  handleConfig.conv_frame_size = 256;
  ESP_ERROR_CHECK(adc_continuous_new_handle(&handleConfig, &adc));
  adc_digi_pattern_config_t pattern = {};
  pattern.atten = ADC_ATTEN_DB_12;
  pattern.channel = ADC_CHANNEL;
  pattern.unit = ADC_UNIT_1;
  pattern.bit_width = 12;
  adc_continuous_config_t config = {};
  config.sample_freq_hz = DMA_HZ;
  config.conv_mode = ADC_CONV_SINGLE_UNIT_1;
  config.format = ADC_DIGI_OUTPUT_FORMAT_TYPE1;
  config.pattern_num = 1;
  config.adc_pattern = &pattern;
  ESP_ERROR_CHECK(adc_continuous_config(adc, &config));
  adcStartMs = millis();
  ESP_ERROR_CHECK(adc_continuous_start(adc));
}

void loop() {
  commands();
  if (static_cast<uint32_t>(millis() - lastHello) >= 2000) {
    hello();
    lastHello = millis();
  }
  alignas(4) uint8_t buffer[256];
  uint32_t bytesRead = 0;
  const auto result = adc_continuous_read(adc, buffer, sizeof(buffer), &bytesRead, 10);
  if (result == ESP_ERR_TIMEOUT) return;
  // Overflow invalidates any partial hit. Fail visibly rather than fabricate peaks.
  if (result != ESP_OK) {
    Serial.println("ERR,ADC");
    ESP_ERROR_CHECK(result);
  }
  static uint32_t decimationCount = 0;
  static uint16_t selectedRaw = 0;
  static float largestDeviation = -1;
  for (uint32_t offset = 0; offset < bytesRead; offset += SOC_ADC_DIGI_RESULT_BYTES) {
    const auto *sample = reinterpret_cast<const adc_digi_output_data_t *>(buffer + offset);
    if (sample->type1.channel != ADC_CHANNEL) continue;
    const uint16_t raw = sample->type1.data;
    const float deviation = std::abs(static_cast<float>(raw) - baseline);
    if (deviation > largestDeviation) {
      selectedRaw = raw;
      largestDeviation = deviation;
    }
    if (++decimationCount == DECIMATION) {
      processSample(selectedRaw);
      decimationCount = 0;
      largestDeviation = -1;
    }
  }
}
