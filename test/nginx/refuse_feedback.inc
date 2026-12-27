# refuses deployment feedback, everything else (including cancelation feedback) is forwarded
location ~*/.*/controller/v1/test-target/deploymentBase/.*/feedback {
    return 503;
}
