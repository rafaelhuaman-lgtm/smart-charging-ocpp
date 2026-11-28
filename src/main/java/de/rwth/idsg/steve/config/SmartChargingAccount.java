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
package de.rwth.idsg.steve.config;

import de.rwth.idsg.steve.repository.WebUserRepository;
import jooq.steve.db.tables.records.WebUserRecord;
import org.jooq.JSON;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.event.ContextRefreshedEvent;
import org.springframework.context.event.EventListener;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Component;
import java.util.UUID;

/** Opt-in initial provisioning. Never changes an existing user's credentials. */
@Component
public class SmartChargingAccount {
    private final WebUserRepository users;
    private final PasswordEncoder encoder;
    private final String secret;

    public SmartChargingAccount(WebUserRepository users, PasswordEncoder encoder,
                                @Value("${SMC_API_BOOTSTRAP_SECRET:}") String secret) {
        this.users = users;
        this.encoder = encoder;
        this.secret = secret;
    }

    @EventListener
    public void initialize(ContextRefreshedEvent event) {
        if (secret.isBlank() || users.userExists("smc-controller")) return;
        if (secret.length() < 32) throw new IllegalArgumentException("SMC API secret requires at least 32 characters");
        users.createUser(new WebUserRecord().setUsername("smc-controller")
            .setPassword(encoder.encode(UUID.randomUUID().toString()))
            .setApiPassword(encoder.encode(secret)).setEnabled(true)
            .setAuthorities(JSON.json("[\"SMC_CONTROL\"]")));
    }
}
