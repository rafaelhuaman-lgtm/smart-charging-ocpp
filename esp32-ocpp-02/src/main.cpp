#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>
#include <MicroOcpp.h>
#include <MicroOcpp/Core/Configuration.h>
#include <MicroOcpp/Model/Transactions/Transaction.h>
#include <cstring>

constexpr auto chargePointId = "ESP32_TEST_02";
constexpr auto testTag = "ESP32_LAB_02";
Preferences settings;
Preferences meterStorage;

struct MeterCheckpoint {
    int32_t totalWh = 0;
    int32_t sessionStartWh = 0;
    int32_t transactionId = -1;
};

MeterCheckpoint savedMeter;
bool meterStorageReady = false;

constexpr float nominalPowerW = 7400.0f;
constexpr uint32_t admissionDelayMs = 30000;
constexpr double batteryCapacityWh = 4000.0;
constexpr double initialSoc = 55.0;
constexpr double taperStartSoc = 85.0;
constexpr double targetSoc = 95.0;
constexpr float taperEndW = 1000.0f;
float limitW = -1.0f;
float powerW = 0.0f;
double energyWh = 0.0;
double sessionStartWh = 0.0;
uint32_t lastStatusMs = 0;
uint32_t lastMeterUpdateMs = 0;
uint32_t transactionStartedMs = 0;
int activeTransactionId = -1;
int requestedProfileTransactionId = -1;
int acceptedProfileTransactionId = -1;
int transactionWithoutCheckpoint = -1;

int runningTransactionId() {
    const auto& transaction = getTransaction(1);
    return transaction && transaction->isRunning() ? transaction->getTransactionId() : -1;
}

void restoreMeter() {
    meterStorageReady = meterStorage.begin("ocpp-meter", false);
    if (meterStorageReady && meterStorage.isKey("checkpoint")) {
        const auto read = meterStorage.getBytes("checkpoint", &savedMeter, sizeof(savedMeter));
        meterStorageReady = read == sizeof(savedMeter) && savedMeter.sessionStartWh >= 0
            && savedMeter.totalWh >= savedMeter.sessionStartWh && savedMeter.transactionId >= -1;
    }
    if (!meterStorageReady) {
        savedMeter = {};
        Serial.println("Error de almacenamiento del medidor; carga bloqueada");
    }
    energyWh = savedMeter.totalWh;
    if (meterStorageReady) {
        Serial.printf("Contador restaurado: %ld Wh\n", static_cast<long>(savedMeter.totalWh));
    }
}

int readEnergyWh() {
    if (activeTransactionId >= 0 && activeTransactionId == transactionWithoutCheckpoint) {
        return savedMeter.totalWh;
    }
    // Guardar antes de publicar: tras un corte, el contador anterior sigue disponible.
    MeterCheckpoint next;
    next.totalWh = static_cast<int32_t>(energyWh);
    next.sessionStartWh = static_cast<int32_t>(sessionStartWh);
    next.transactionId = activeTransactionId;
    if (meterStorageReady && (next.totalWh != savedMeter.totalWh
            || next.sessionStartWh != savedMeter.sessionStartWh
            || next.transactionId != savedMeter.transactionId)) {
        if (meterStorage.putBytes("checkpoint", &next, sizeof(next)) == sizeof(next)) {
            savedMeter = next;
        } else {
            meterStorageReady = false;
            powerW = 0.0f;
            Serial.println("No se pudo guardar el medidor; carga bloqueada");
        }
    }
    return savedMeter.totalWh;
}

double vehicleSoc() {
    const double soc = initialSoc + (energyWh - sessionStartWh) * 100.0 / batteryCapacityWh;
    return soc < targetSoc ? soc : targetSoc;
}

float vehicleAcceptanceW(double soc) {
    if (soc >= targetSoc) {
        return 0.0f;
    }
    if (soc <= taperStartSoc) {
        return nominalPowerW;
    }
    const double progress = (soc - taperStartSoc) / (targetSoc - taperStartSoc);
    return nominalPowerW - static_cast<float>(progress * (nominalPowerW - taperEndW));
}

void updateMeter() {
    const uint32_t now = millis();
    energyWh += static_cast<double>(powerW) * (now - lastMeterUpdateMs) / 3600000.0;
    lastMeterUpdateMs = now;

    const int transactionId = runningTransactionId();
    if (transactionId != activeTransactionId) {
        activeTransactionId = transactionId;
        transactionStartedMs = now;
        sessionStartWh = energyWh;
        lastStatusMs = now;
    }
    const bool permitted = meterStorageReady && transactionId >= 0
        && transactionId != transactionWithoutCheckpoint
        && transactionId == acceptedProfileTransactionId
        && now - transactionStartedMs >= admissionDelayMs && ocppPermitsCharge(1);
    const double soc = vehicleSoc();
    const float acceptanceW = vehicleAcceptanceW(soc);
    powerW = permitted && limitW > 0.0f
        ? (limitW < acceptanceW ? limitW : acceptanceW)
        : 0.0f;
    if (transactionId >= 0 && now - lastStatusMs >= 5000) {
        lastStatusMs = now;
        Serial.printf("SOC: %.1f %% | Perfil: %.0f W | Aceptacion: %.0f W | Consumo: %.0f W\n",
                      soc, limitW, acceptanceW, powerW);
    }
}

void handleSerial(bool ocppReady = false) {
    if (!Serial.available()) {
        return;
    }
    String command = Serial.readStringUntil('\n');
    command.trim();
    if (command == "START" && ocppReady && !meterStorageReady) {
        Serial.println("Inicio bloqueado: almacenamiento del medidor no disponible");
    } else if (command == "START" && ocppReady) {
        Serial.println(beginTransaction(testTag) ? "Inicio solicitado" : "No se pudo solicitar inicio");
    } else if (command == "STOP" && ocppReady) {
        Serial.println(endTransaction() ? "Cierre solicitado" : "No hay transaccion para cerrar");
    }
    if (command == "RESET") {
        settings.begin("ocpp-test", false);
        if (settings.clear()) {
            Serial.println("Configuracion borrada. Reiniciando...");
            settings.end();
            delay(250);
            ESP.restart();
        }
        settings.end();
    }
}

String readSetting(const char *key, const char *prompt) {
    String value = settings.getString(key);
    if (!value.isEmpty()) {
        return value;
    }
    Serial.println(prompt);
    while (value.isEmpty()) {
        if (Serial.available()) {
            value = Serial.readStringUntil('\n');
            if (value.endsWith("\r")) {
                value.remove(value.length() - 1);
            }
        }
        delay(20);
    }
    if (value == "RESET") {
        settings.clear();
        settings.end();
        ESP.restart();
    }
    settings.putString(key, value);
    return value;
}

void setup() {
    Serial.begin(115200);
    restoreMeter();
    settings.begin("ocpp-test", false);
    const auto ssid = readSetting("ssid", "Wi-Fi SSID:");
    const auto password = readSetting("password", "Wi-Fi password:");
    const auto url = readSetting("url", "SteVe WebSocket base URL:");
    settings.end();
    WiFi.mode(WIFI_STA);
    WiFi.begin(ssid.c_str(), password.c_str());
    while (WiFi.status() != WL_CONNECTED) {
        handleSerial();
        delay(500);
    }
    Serial.print("Wi-Fi IP: ");
    Serial.println(WiFi.localIP());
    mocpp_initialize(url.c_str(), chargePointId, "ESP32 Test", "Lab");
    activeTransactionId = runningTransactionId();
    if (activeTransactionId >= 0 && activeTransactionId == savedMeter.transactionId) {
        sessionStartWh = savedMeter.sessionStartWh;
    } else {
        sessionStartWh = energyWh;
        if (activeTransactionId >= 0) {
            transactionWithoutCheckpoint = activeTransactionId;
            Serial.println("Sesion recuperada sin contador asociado; envia STOP antes de START");
        }
    }
    setConnectorPluggedInput([]() { return true; });
    transactionStartedMs = lastMeterUpdateMs = millis();
    setEnergyMeterInput(readEnergyWh);
    setPowerMeterInput([]() { return powerW; });
    setSmartChargingPowerOutput([](float watts) {
        limitW = watts;
        Serial.printf("Limite OCPP: %.0f W\n", watts);
    });
    setOnReceiveRequest("SetChargingProfile", [](JsonObject payload) {
        requestedProfileTransactionId = -1;
        const JsonObject profile = payload["csChargingProfiles"].as<JsonObject>();
        const int transactionId = profile["transactionId"] | -1;
        const char *purpose = profile["chargingProfilePurpose"] | "";
        const char *unit = profile["chargingSchedule"]["chargingRateUnit"] | "";
        if ((payload["connectorId"] | -1) == 1 && transactionId >= 0
                && transactionId == runningTransactionId()
                && std::strcmp(purpose, "TxProfile") == 0 && std::strcmp(unit, "W") == 0) {
            requestedProfileTransactionId = transactionId;
        }
    });
    setOnSendConf("SetChargingProfile", [](JsonObject payload) {
        const char *status = payload["status"] | "";
        if (requestedProfileTransactionId >= 0 && std::strcmp(status, "Accepted") == 0) {
            acceptedProfileTransactionId = requestedProfileTransactionId;
        }
        requestedProfileTransactionId = -1;
    });
    MicroOcpp::declareConfiguration<int>("MeterValueSampleInterval", 5)->setInt(5);
    MicroOcpp::declareConfiguration<const char*>("MeterValuesSampledData", "")
        ->setString("Energy.Active.Import.Register,Power.Active.Import");
    Serial.println("Prueba OCPP: START / STOP");
}

void loop() {
    updateMeter();
    handleSerial(true);
    mocpp_loop();
    delay(5);
}
