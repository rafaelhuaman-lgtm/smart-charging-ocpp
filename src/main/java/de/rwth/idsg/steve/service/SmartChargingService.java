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
package de.rwth.idsg.steve.service;

import de.rwth.idsg.steve.SteveException;
import de.rwth.idsg.steve.ocpp.task.SetChargingProfileTaskAdhoc;
import de.rwth.idsg.steve.service.ChargePointServiceClient;
import de.rwth.idsg.steve.service.TransactionService;
import de.rwth.idsg.steve.web.dto.OcppOperationResponse;
import de.rwth.idsg.steve.web.dto.RestCallback;
import de.rwth.idsg.steve.web.dto.ocpp.MultipleChargePointSelect;
import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import lombok.RequiredArgsConstructor;
import ocpp.cp._2015._10.*;
import org.springframework.web.bind.annotation.*;
import java.math.BigDecimal;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;

/** Versioned extension for session power ceilings; no persisted profile or HTML dependency. */
@org.springframework.stereotype.Service
@RequiredArgsConstructor
public class SmartChargingService {
    private final ChargePointServiceClient client;
    private final TransactionService transactions;

    public record LimitRequest(
        @NotBlank String chargeBoxId,
        @Min(1) @Max(1000) int connectorId,
        @Positive int transactionId,
        @NotNull @DecimalMin("0") @DecimalMax("1000") @Digits(integer=4, fraction=4) BigDecimal limitKw
    ) {}

    public OcppOperationResponse<ChargingProfileStatus> limit(LimitRequest request) throws Exception {
        var transaction = transactions.getTransaction(request.transactionId());
        if (transaction == null || transaction.getStopTimestamp() != null || transaction.getStopValue() != null
            || !request.chargeBoxId().equals(transaction.getChargeBoxId())
            || request.connectorId() != transaction.getConnectorId()) {
            throw new SteveException.BadRequest("Transaction must be active at this station and connector");
        }
        var params = new MultipleChargePointSelect();
        params.setChargeBoxIdList(List.of(request.chargeBoxId()));
        client.prepareAndCheck(params);
        var profile = new ChargingProfile()
            .withChargingProfileId(900000 + request.connectorId())
            .withTransactionId(request.transactionId())
            .withStackLevel(request.chargeBoxId().matches("ESP32_TEST_0[1-3]") ? 8 : 50)
            .withChargingProfilePurpose(ChargingProfilePurposeType.TX_PROFILE)
            .withChargingProfileKind(ChargingProfileKindType.RELATIVE)
            .withChargingSchedule(new ChargingSchedule()
                .withChargingRateUnit(ChargingRateUnitType.W)
                .withChargingSchedulePeriod(List.of(new ChargingSchedulePeriod()
                    .withStartPeriod(0).withLimit(request.limitKw().multiply(BigDecimal.valueOf(1000))))));
        var task = new SetChargingProfileTaskAdhoc(params, new SetChargingProfileRequest()
            .withConnectorId(request.connectorId()).withCsChargingProfiles(profile));
        var callback = new RestCallback<ChargingProfileStatus>(Duration.ofSeconds(6), new CountDownLatch(1));
        callback.setTaskId(client.setChargingProfile(task, callback));
        callback.waitForResponses();
        return OcppOperationResponse.from(callback);
    }
}
