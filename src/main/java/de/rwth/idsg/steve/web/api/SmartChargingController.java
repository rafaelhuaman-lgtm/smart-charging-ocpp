/*
 * SteVe - SteckdosenVerwaltung - https://github.com/steve-community/steve
 * Copyright (C) 2013-2026 SteVe Community Team
 * All Rights Reserved.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */
package de.rwth.idsg.steve.web.api;

import de.rwth.idsg.steve.service.SmartChargingService;
import de.rwth.idsg.steve.service.SmartChargingService.LimitRequest;
import de.rwth.idsg.steve.web.dto.OcppOperationResponse;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import ocpp.cp._2015._10.ChargingProfileStatus;
import org.springframework.web.bind.annotation.*;
import java.util.Map;

/**
 * Extensión incorporada para el proyecto de titulación
 * «Sistema de gestión inteligente de estaciones de carga
 * basado en el protocolo OCPP para vehículos eléctricos».
 *
 * Expone una interfaz REST para recibir los límites calculados
 * por el controlador Python y delegar su procesamiento en
 * SmartChargingService.
 */
@RestController
@RequestMapping(value = "/api/v1/smart-charging", produces = "application/json")
@RequiredArgsConstructor
public class SmartChargingController {
    private final SmartChargingService service;

    @GetMapping("/capabilities")
    public Map<String, Object> capabilities() {
        return Map.of("contractVersion", 1, "unit", "kW", "profilePurpose", "TxProfile",
                      "profileIdBase", 900000, "stackLevel", 50, "confirmation", "OCPP response, not measured power");
    }

    @PostMapping("/limits")
    public OcppOperationResponse<ChargingProfileStatus> limit(@RequestBody @Valid LimitRequest request) throws Exception {
        return service.limit(request);
    }
}
