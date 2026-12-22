package edu.hdu.properties;

import lombok.Data;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
public class GenerationProperties {

    @Value("${aliyun.dash-scope.api-key}")
    private String apiKey;

    @Value("${aliyun.dash-scope.model}")
    private String model;

    @Value("${aliyun.dash-scope.top-p}")
    private Double topP;


}
