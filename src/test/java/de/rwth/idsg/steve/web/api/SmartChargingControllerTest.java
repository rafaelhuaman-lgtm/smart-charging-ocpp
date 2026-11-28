package de.rwth.idsg.steve.web.api;

import de.rwth.idsg.steve.repository.dto.Transaction;
import de.rwth.idsg.steve.service.ChargePointServiceClient;
import de.rwth.idsg.steve.service.TransactionService;
import de.rwth.idsg.steve.ocpp.task.SetChargingProfileTask;
import de.rwth.idsg.steve.web.dto.RestCallback;
import org.junit.jupiter.api.Test;
import org.joda.time.DateTime;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import java.util.List;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class SmartChargingControllerTest {
    private final ChargePointServiceClient client = mock(ChargePointServiceClient.class);
    private final TransactionService transactions = mock(TransactionService.class);
    private final SmartChargingController controller = new SmartChargingController(new de.rwth.idsg.steve.service.SmartChargingService(client, transactions));
    private final org.springframework.test.web.servlet.MockMvc mvc = MockMvcBuilders.standaloneSetup(controller)
        .setControllerAdvice(new ApiControllerAdvice()).build();

    @Test void invalidLimitsAreRejectedBeforeDispatch() throws Exception {
        for (String payload : List.of(
            "{\"chargeBoxId\":\"A\",\"connectorId\":1,\"transactionId\":2,\"limitKw\":-1}",
            "{\"chargeBoxId\":\"A\",\"connectorId\":0,\"transactionId\":2,\"limitKw\":2}",
            "{\"chargeBoxId\":\"A\",\"connectorId\":1,\"transactionId\":2,\"limitKw\":1001}",
            "{\"chargeBoxId\":\"A\",\"connectorId\":1,\"transactionId\":2}")) {
            mvc.perform(post("/api/v1/smart-charging/limits").contentType(MediaType.APPLICATION_JSON).content(payload))
                .andExpect(status().isBadRequest());
        }
        verifyNoInteractions(client);
    }

    @Test void wrongStationConnectorAndStoppedTransactionAreRejected() throws Exception {
        for (Transaction tx : List.of(
            Transaction.builder().id(2).chargeBoxId("OTHER").connectorId(1).build(),
            Transaction.builder().id(2).chargeBoxId("A").connectorId(2).build(),
            Transaction.builder().id(2).chargeBoxId("A").connectorId(1).stopTimestamp(DateTime.now()).build())) {
            when(transactions.getTransaction(2)).thenReturn(tx);
            mvc.perform(post("/api/v1/smart-charging/limits").contentType(MediaType.APPLICATION_JSON)
                .content("{\"chargeBoxId\":\"A\",\"connectorId\":1,\"transactionId\":2,\"limitKw\":4.5}"))
                .andExpect(status().isBadRequest());
        }
        verifyNoInteractions(client);
    }

    @Test void profileUsesWattsAndStableIdentityIncludingZero() throws Exception {
        when(transactions.getTransaction(2)).thenReturn(Transaction.builder().id(2).chargeBoxId("A").connectorId(1).build());
        doAnswer(invocation -> {
            SetChargingProfileTask task = invocation.getArgument(0);
            RestCallback<ocpp.cp._2015._10.ChargingProfileStatus> cb = invocation.getArgument(1);
            var profile = task.getOcpp16Request().getCsChargingProfiles();
            assertEquals(900001, profile.getChargingProfileId());
            assertEquals(2, profile.getTransactionId());
            assertEquals(ocpp.cp._2015._10.ChargingRateUnitType.W, profile.getChargingSchedule().getChargingRateUnit());
            cb.success(task, "A", ocpp.cp._2015._10.ChargingProfileStatus.ACCEPTED);
            return 7;
        }).when(client).setChargingProfile(any(SetChargingProfileTask.class), any(RestCallback.class));
        for (String kw : List.of("4.5", "0")) {
            var response = controller.limit(new de.rwth.idsg.steve.service.SmartChargingService.LimitRequest("A", 1, 2, new java.math.BigDecimal(kw)));
            assertTrue(response.taskFinished());
            assertEquals(7, response.taskId());
        }
    }
}
